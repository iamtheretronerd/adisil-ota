#!/usr/bin/env python3
"""
Adisil Combi Oven — Factory Rockchip Firmware (.img) Download & Rebuild Tool.

Lets you clone `iamtheretronerd/adisil-ota` on any Mac/Linux machine, fetch the
base `Adisil_CombiOven_DMG10600C101_32WTC.img` (1.71 GB) directly from GitHub
Releases, and bake in a newer APK, a new boot logo, or updated OS version/props
to produce a brand-new USB factory flashing `.img`!

Requirements:
  - Python 3.8+, clang or gcc, `gh` CLI (for `--download-base`), `e2fsprogs` (`debugfs`, `e2fsck`, `resize2fs`)
    macOS: `brew install e2fsprogs gh`
    Ubuntu/Debian: `sudo apt install e2fsprogs clang gh`

Examples:
  # 1. Download the base flashable .img from GitHub Releases:
  python3 tools/update_firmware_img.py --download-only

  # 2. Bake a newer APK + new OS version into a fresh factory USB .img:
  python3 tools/update_firmware_img.py \
      --apk /path/to/app-release.apk \
      --os-version 2026.12.2 \
      --out Adisil_CombiOven_v2.1.img

  # 3. Also replace the vertical U-Boot + Kernel + Android boot logo:
  python3 tools/update_firmware_img.py \
      --apk /path/to/app-release.apk \
      --logo assets/adisil_logo.png \
      --out Adisil_CombiOven_v2.1.img
"""

import argparse
import hashlib
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

REPO = "iamtheretronerd/adisil-ota"
DEFAULT_BASE_IMG = "Adisil_CombiOven_DMG10600C101_32WTC.img"

SPARSE_C = r"""
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#define BLK_SZ 4096
typedef struct __attribute__((packed)) {
    uint32_t magic; uint16_t major_version; uint16_t minor_version;
    uint16_t file_hdr_sz; uint16_t chunk_hdr_sz; uint32_t blk_sz;
    uint32_t total_blks; uint32_t total_chunks; uint32_t image_checksum;
} sparse_header_t;
typedef struct __attribute__((packed)) {
    uint16_t chunk_type; uint16_t reserved1; uint32_t chunk_sz; uint32_t total_sz;
} chunk_header_t;
static int is_zero_blk(const uint8_t *p) {
    const uint64_t *q = (const uint64_t *)p;
    for (int i = 0; i < BLK_SZ / 8; i++) if (q[i] != 0) return 0;
    return 1;
}
static uint32_t emit_file(FILE *out, const char *path, uint32_t *chunks) {
    FILE *in = fopen(path, "rb"); if (!in) { perror(path); exit(1); }
    fseeko(in, 0, SEEK_END); uint64_t fsz = ftello(in); fseeko(in, 0, SEEK_SET);
    uint32_t nblks = (uint32_t)(fsz / BLK_SZ);
    uint8_t *buf = malloc(fsz);
    if (fread(buf, 1, fsz, in) != fsz) { perror("fread"); exit(1); }
    fclose(in);
    uint32_t idx = 0;
    while (idx < nblks) {
        int z = is_zero_blk(buf + (uint64_t)idx * BLK_SZ);
        uint32_t run = 1;
        while (idx + run < nblks && is_zero_blk(buf + (uint64_t)(idx + run) * BLK_SZ) == z) {
            if (!z && run >= 16384) break;
            run++;
        }
        if (z) {
            chunk_header_t ch = {0xCAC2, 0, run, 16}; uint32_t zv = 0;
            fwrite(&ch, sizeof(ch), 1, out); fwrite(&zv, 4, 1, out);
        } else {
            chunk_header_t ch = {0xCAC1, 0, run, 12 + run * BLK_SZ};
            fwrite(&ch, sizeof(ch), 1, out);
            fwrite(buf + (uint64_t)idx * BLK_SZ, 1, (uint64_t)run * BLK_SZ, out);
        }
        (*chunks)++; idx += run;
    }
    free(buf); return nblks;
}
static void emit_dont_care(FILE *out, uint32_t nblks, uint32_t *chunks) {
    if (!nblks) return;
    chunk_header_t ch = {0xCAC3, 0, nblks, 12};
    fwrite(&ch, sizeof(ch), 1, out); (*chunks)++;
}
int main(int argc, char **argv) {
    FILE *out = fopen(argv[1], "wb");
    uint32_t total_blks = (uint32_t)strtoul(argv[2], NULL, 0);
    sparse_header_t sh = {0xed26ff3a, 1, 0, 28, 12, BLK_SZ, total_blks, 0, 0};
    fwrite(&sh, sizeof(sh), 1, out);
    uint32_t chunks = 0, cur_blk = emit_file(out, argv[3], &chunks);
    for (int i = 4; i < argc; i += 2) {
        uint32_t sblk = (uint32_t)strtoul(argv[i + 1], NULL, 0);
        if (sblk > cur_blk) { emit_dont_care(out, sblk - cur_blk, &chunks); cur_blk = sblk; }
        cur_blk += emit_file(out, argv[i], &chunks);
    }
    if (cur_blk < total_blks) emit_dont_care(out, total_blks - cur_blk, &chunks);
    sh.total_chunks = chunks;
    fseeko(out, 0, SEEK_SET); fwrite(&sh, sizeof(sh), 1, out); fclose(out);
    return 0;
}
"""

RKCRC_C = r"""
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
static uint32_t tbl[256];
int main(int argc, char **argv) {
    for (int i = 0; i < 256; i++) {
        uint32_t c = (uint32_t)i << 24;
        for (int j = 0; j < 8; j++) c = (c & 0x80000000U) ? ((c << 1) ^ 0x04c10db7U) : (c << 1);
        tbl[i] = c;
    }
    FILE *f = fopen(argv[1], "r+b");
    uint64_t off = strtoull(argv[2], NULL, 0), len = strtoull(argv[3], NULL, 0);
    fseeko(f, off, SEEK_SET);
    size_t bsz = 16 * 1024 * 1024; uint8_t *buf = malloc(bsz); uint32_t crc = 0;
    while (len > 0) {
        size_t n = len > bsz ? bsz : (size_t)len;
        size_t r = fread(buf, 1, n, f);
        for (size_t i = 0; i < r; i++) crc = (crc << 8) ^ tbl[((crc >> 24) ^ buf[i]) & 0xff];
        len -= r;
    }
    fseeko(f, off + strtoull(argv[3], NULL, 0), SEEK_SET);
    fwrite(&crc, 4, 1, f); fclose(f); free(buf);
    return 0;
}
"""


def find_e2_tool(name):
    for p in [
        shutil.which(name),
        f"/opt/homebrew/opt/e2fsprogs/sbin/{name}",
        f"/usr/local/opt/e2fsprogs/sbin/{name}",
        f"/sbin/{name}",
        f"/usr/sbin/{name}",
    ]:
        if p and os.path.isfile(p):
            return p
    sys.exit(f"Required tool '{name}' not found. Install e2fsprogs (`brew install e2fsprogs` or `apt install e2fsprogs`).")


def ensure_base_img(path, repo, tag=None):
    if os.path.isfile(path):
        return path
    print(f"Base image '{path}' not found locally — downloading from GitHub Release {repo}@{tag or 'latest'} ...")
    cmd = ["gh", "release", "download"] + ([tag] if tag else []) + ["--repo", repo, "-p", "*.img", "-D", os.path.dirname(os.path.abspath(path)) or "."]
    subprocess.run(cmd, check=True)
    if not os.path.isfile(path):
        # Fallback if release asset had a different .img filename
        imgs = [f for f in os.listdir(".") if f.endswith(".img")]
        if not imgs:
            sys.exit("No .img asset found in GitHub Release.")
        return imgs[0]
    return path


def boot_img_id(b):
    """SHA-1 id stored at offset 576 of an Android boot image header (v0-v2)."""
    k, _, r, _, s, _, _, pg, ver, _ = struct.unpack("<10I", b[8:48])
    al = lambda x: ((x + pg - 1) // pg) * pg
    h = hashlib.sha1()
    ko = pg; ro = ko + al(k); so = ro + al(r); nxt = so + al(s)
    for off, sz in ((ko, k), (ro, r), (so, s)):
        h.update(b[off:off + sz]); h.update(struct.pack("<I", sz))
    if ver >= 1:
        rd, = struct.unpack("<I", b[1632:1636]); h.update(b[nxt:nxt + rd]); h.update(struct.pack("<I", rd)); nxt += al(rd)
    if ver >= 2:
        dt, = struct.unpack("<I", b[1648:1652]); h.update(b[nxt:nxt + dt]); h.update(struct.pack("<I", dt))
    return h.digest()


def write_bootanimation_zip(frame_png_bytes, out_zip):
    """Deterministic, uncompressed 600x1024 single-frame bootanimation.zip."""
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in (("desc.txt", b"600 1024 15\nc 0 0 part0\n"),
                           ("part0/0000.png", frame_png_bytes),
                           ("part0/0001.png", frame_png_bytes)):
            zi = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, data)


def patch_boot_logos_and_anim(logo_png, boot_img_path, out_bootanim_zip):
    """--logo: a full 600x1024 portrait frame (used as-is, e.g. the app's
    android/app/src/main/res/drawable/launch_screen.png, so every boot stage is
    pixel-identical to the app's launch window), or a plain logo that is scaled
    to 320 px wide and centred on black."""
    from PIL import Image

    src = Image.open(logo_png)
    if src.size == (600, 1024):
        portrait = src.convert("RGB")
        with open(logo_png, "rb") as f:
            frame_bytes = f.read()
    else:
        logo = src.convert("RGBA")
        if logo.width > 420:
            logo = logo.resize((320, int(round(logo.height * 320 / logo.width))), Image.Resampling.LANCZOS)
        portrait = Image.new("RGB", (600, 1024), (0, 0, 0))
        portrait.paste(logo, ((600 - logo.width) // 2, (1024 - logo.height) // 2), logo)
        buf = io.BytesIO(); portrait.save(buf, "PNG", optimize=True); frame_bytes = buf.getvalue()

    write_bootanimation_zip(frame_bytes, out_bootanim_zip)

    # U-Boot/kernel logo: centre 600x600, 90 deg CCW pre-rotation for the 90 deg CW mounted 1024x600 panel
    sq = portrait.crop((0, 212, 600, 812)).transpose(Image.Transpose.ROTATE_90)
    w, h = sq.size
    stride = ((w * 3 + 3) // 4) * 4
    ibytes = stride * h
    hdr = struct.pack("<2sIHHI", b"BM", 54 + ibytes, 0, 0, 54)
    dib = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 24, 0, ibytes, 2835, 2835, 0, 0)
    raw = sq.tobytes()
    bmp_buf = bytearray(hdr + dib)
    for y in range(h):
        row = raw[y * w * 3 : (y + 1) * w * 3]
        bgr = bytearray(w * 3)
        bgr[0::3] = row[2::3]; bgr[1::3] = row[1::3]; bgr[2::3] = row[0::3]
        bmp_buf.extend(bgr + b"\0" * (stride - w * 3))

    with open(boot_img_path, "rb") as bf:
        boot_b = bytearray(bf.read())
    k_sz, _, r_sz, _, s_sz, _, _, page_sz, hdr_ver, _ = struct.unpack("<10I", boot_b[8:48])
    align = lambda x: ((x + page_sz - 1) // page_sz) * page_sz
    s_off = page_sz + align(k_sz) + align(r_sz)
    rsce = bytearray(boot_b[s_off : s_off + s_sz])
    _, _, _, tbl_off, tbl_eblk, _, tbl_cnt = struct.unpack("<HHBBBBI", rsce[4:16])
    replaced = []
    for i in range(tbl_cnt):
        ent = rsce[(tbl_off + i * tbl_eblk) * 512 : (tbl_off + (i + 1) * tbl_eblk) * 512]
        fn = bytes(ent[4:260]).split(b"\x00")[0].decode()
        c_blk, c_sz = struct.unpack("<II", ent[260:268])
        if fn in ("logo.bmp", "logo_kernel.bmp"):
            if len(bmp_buf) != c_sz:
                sys.exit(f"{fn} in boot.img is {c_sz} bytes, new logo is {len(bmp_buf)}")
            rsce[c_blk * 512 : c_blk * 512 + c_sz] = bmp_buf
            replaced.append(fn)
    if sorted(replaced) != ["logo.bmp", "logo_kernel.bmp"]:
        sys.exit(f"boot.img resource: expected logo.bmp + logo_kernel.bmp, found {replaced}")
    boot_b[s_off : s_off + s_sz] = rsce
    boot_b[576:608] = boot_img_id(bytes(boot_b)).ljust(32, b"\0")   # keep the header id valid
    with open(boot_img_path, "wb") as bf:
        bf.write(boot_b)


def main():
    ap = argparse.ArgumentParser(description="Download or update the Adisil Rockchip .img firmware.")
    ap.add_argument("--base-img", default=DEFAULT_BASE_IMG, help=f"Base .img (default: {DEFAULT_BASE_IMG})")
    ap.add_argument("--repo", default=REPO, help="GitHub repo hosting base .img release")
    ap.add_argument("--release-tag", default=None, help="GitHub Release tag for --download-only / missing base .img (default: latest release)")
    ap.add_argument("--download-only", action="store_true", help="Only download the base .img from GitHub Releases")
    ap.add_argument("--apk", help="New signed com.aco APK to embed into /system/app/AdisilOven")
    ap.add_argument("--logo", help="New PNG boot logo to embed into U-Boot, Kernel, and Android bootanimation")
    ap.add_argument("--os-version", help="Stamp a new ro.adisil.os.version in /system/build.prop")
    ap.add_argument("--out", help="Output .img filename (default: overwrites --base-img or Adisil_Updated.img)")
    args = ap.parse_args()

    base_img = ensure_base_img(args.base_img, args.repo, args.release_tag)
    if args.download_only:
        print(f"✔ Base firmware image ready at: {base_img}")
        return

    if not any([args.apk, args.logo, args.os_version]):
        ap.error("Provide --apk, --logo, and/or --os-version (or --download-only)")

    debugfs = find_e2_tool("debugfs")
    e2fsck = find_e2_tool("e2fsck")
    cc = shutil.which("clang") or shutil.which("gcc")
    if not cc:
        sys.exit("clang or gcc is required to compile fast sparse/RKCRC helpers.")

    out_img = args.out or "Adisil_CombiOven_Updated.img"
    work = tempfile.mkdtemp(prefix="adisil_fwbuild_")
    try:
        sp_c = os.path.join(work, "sp.c"); sp_bin = os.path.join(work, "sp")
        rk_c = os.path.join(work, "rk.c"); rk_bin = os.path.join(work, "rk")
        with open(sp_c, "w") as f: f.write(SPARSE_C)
        with open(rk_c, "w") as f: f.write(RKCRC_C)
        subprocess.run([cc, "-O3", sp_c, "-o", sp_bin], check=True)
        subprocess.run([cc, "-O3", rk_c, "-o", rk_bin], check=True)

        rkfw_dir = os.path.join(work, "rkfw")
        os.makedirs(rkfw_dir, exist_ok=True)
        print(f"1. Unpacking {base_img} ...")
        with open(base_img, "rb") as f:
            rkfw_hdr = bytearray(f.read(0x66))
            boot_off, boot_sz, fw_off, _ = struct.unpack("<IIII", rkfw_hdr[25:41])
            f.seek(boot_off); boot_loader = f.read(boot_sz)
            f.seek(fw_off); rkaf_hdr = bytearray(f.read(0x800))
            nparts, = struct.unpack("<I", rkaf_hdr[0x88:0x8c])
            for i in range(nparts):
                e = rkaf_hdr[0x8c + i * 112 : 0x8c + (i + 1) * 112]
                fname = bytes(e[32:92]).split(b"\x00")[0].decode()
                _, pos, _, _, fsz = struct.unpack("<IIIII", e[92:112])
                dst = os.path.join(rkfw_dir, fname)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                f.seek(fw_off + pos)
                rem = fsz
                with open(dst, "wb") as out:
                    while rem > 0:
                        c = f.read(min(rem, 16 * 1024 * 1024)); out.write(c); rem -= len(c)

        # Unsparse super.img
        raw_super = os.path.join(work, "super.raw")
        with open(os.path.join(rkfw_dir, "Image/super.img"), "rb") as f, open(raw_super, "wb") as out:
            sh = f.read(28)
            _, _, _, _, chdr, bsz, tblks, tchunks, _ = struct.unpack("<IHHHHIIII", sh)
            for _ in range(tchunks):
                ch = f.read(chdr)
                ct, _, cb, ctot = struct.unpack("<HHII", ch[:12])
                dsz = ctot - chdr; ob = cb * bsz
                if ct == 0xCAC1:
                    rem = dsz
                    while rem > 0:
                        c = f.read(min(rem, 16 * 1024 * 1024)); out.write(c); rem -= len(c)
                elif ct == 0xCAC2:
                    v = f.read(4); blk = v * (min(ob, 1048576) // 4); rem = ob
                    while rem > 0:
                        n = min(rem, len(blk)); out.write(blk[:n]); rem -= n
                elif ct == 0xCAC3:
                    if dsz: f.read(dsz)
                    out.seek(ob, os.SEEK_CUR)
            out.truncate(tblks * bsz)

        pdir = os.path.join(work, "parts"); os.makedirs(pdir, exist_ok=True)
        part_order = []
        with open(raw_super, "rb") as f:
            meta_1mb = bytearray(f.read(1024 * 1024))
            hdr = meta_1mb[0x3000 : 0x3000 + 128]
            p_off, p_num, p_esz = struct.unpack("<III", hdr[80:92])
            e_off, e_num, e_esz = struct.unpack("<III", hdr[92:104])
            f.seek(0x3000 + 128 + e_off)
            exts = [struct.unpack("<QIQI", f.read(e_esz)[:24]) for _ in range(e_num)]
            f.seek(0x3000 + 128 + p_off)
            pdefs = [f.read(p_esz) for _ in range(p_num)]
            for pd in pdefs:
                pname = pd[:36].split(b"\x00")[0].decode()
                part_order.append(pname)
                _, fe, _, _ = struct.unpack("<IIII", pd[36:52])
                nsec, _, ssec, _ = exts[fe]
                f.seek(ssec * 512); rem = nsec * 512
                with open(os.path.join(pdir, f"{pname}.img"), "wb") as pf:
                    while rem > 0:
                        c = f.read(min(rem, 16 * 1024 * 1024)); pf.write(c); rem -= len(c)
        os.unlink(raw_super)

        sys_img = os.path.join(pdir, "system.img")
        prod_img = os.path.join(pdir, "product.img")
        se_file = os.path.join(work, "se_sys")
        with open(se_file, "wb") as sf:
            sf.write(b"u:object_r:system_file:s0\x00")

        sys_cmds = []

        if args.logo:
            print("2. Updating U-Boot logo, Kernel logo, and Android bootanimation.zip ...")
            ba_zip = os.path.join(work, "bootanimation.zip")
            patch_boot_logos_and_anim(args.logo, os.path.join(rkfw_dir, "Image/boot.img"), ba_zip)
            sys_cmds.extend([
                'rm "/system/media/bootanimation.zip"',
                f'write "{ba_zip}" "/system/media/bootanimation.zip"',
                'set_inode_field "/system/media/bootanimation.zip" mode 0100644',
                'set_inode_field "/system/media/bootanimation.zip" uid 0',
                'set_inode_field "/system/media/bootanimation.zip" gid 0',
                f'ea_set -f "{se_file}" "/system/media/bootanimation.zip" security.selinux',
            ])
            p_cmd = os.path.join(work, "prod.cmds")
            with open(p_cmd, "w") as pf:
                pf.write("\n".join([
                    'rm "/media/bootanimation.zip"',
                    f'write "{ba_zip}" "/media/bootanimation.zip"',
                    'set_inode_field "/media/bootanimation.zip" mode 0100644',
                    'set_inode_field "/media/bootanimation.zip" uid 0',
                    'set_inode_field "/media/bootanimation.zip" gid 0',
                    f'ea_set -f "{se_file}" "/media/bootanimation.zip" security.selinux',
                ]) + "\n")
            subprocess.run([debugfs, "-w", "-f", p_cmd, prod_img], check=True, capture_output=True)
            subprocess.run([e2fsck, "-fy", prod_img], check=False, capture_output=True)

        if args.apk:
            print(f"2. Embedding new APK: {args.apk} ...")
            apk_abs = os.path.abspath(args.apk)
            sys_cmds.extend([
                'rm "/system/app/AdisilOven/AdisilOven.apk"',
                f'write "{apk_abs}" "/system/app/AdisilOven/AdisilOven.apk"',
                'set_inode_field "/system/app/AdisilOven/AdisilOven.apk" mode 0100644',
                'set_inode_field "/system/app/AdisilOven/AdisilOven.apk" uid 0',
                'set_inode_field "/system/app/AdisilOven/AdisilOven.apk" gid 0',
                f'ea_set -f "{se_file}" "/system/app/AdisilOven/AdisilOven.apk" security.selinux',
            ])
            # Remove every old native library first, so libraries from an older build
            # (e.g. debug-only libflipper.so) never linger next to the new APK.
            ls_out = subprocess.run([debugfs, "-R", "ls -p /system/app/AdisilOven/lib/arm64", sys_img],
                                    capture_output=True, text=True).stdout
            for line in ls_out.splitlines():
                parts = line.split("/")
                if len(parts) >= 6 and parts[5].endswith(".so"):
                    sys_cmds.append(f'rm "/system/app/AdisilOven/lib/arm64/{parts[5]}"')
            libs_dir = os.path.join(work, "arm64_libs"); os.makedirs(libs_dir, exist_ok=True)
            with zipfile.ZipFile(apk_abs) as z:
                for n in z.namelist():
                    if n.startswith("lib/arm64-v8a/") and n.endswith(".so"):
                        so_name = os.path.basename(n)
                        so_p = os.path.join(libs_dir, so_name)
                        with open(so_p, "wb") as sf: sf.write(z.read(n))
                        sys_cmds.extend([
                            f'write "{so_p}" "/system/app/AdisilOven/lib/arm64/{so_name}"',
                            f'set_inode_field "/system/app/AdisilOven/lib/arm64/{so_name}" mode 0100644',
                            f'set_inode_field "/system/app/AdisilOven/lib/arm64/{so_name}" uid 0',
                            f'set_inode_field "/system/app/AdisilOven/lib/arm64/{so_name}" gid 0',
                            f'ea_set -f "{se_file}" "/system/app/AdisilOven/lib/arm64/{so_name}" security.selinux',
                        ])

        if args.os_version:
            print(f"2. Stamping Adisil OS version: {args.os_version} ...")
            sprop = subprocess.run([debugfs, "-R", "cat /system/build.prop", sys_img], capture_output=True, text=True, check=True).stdout.splitlines()
            new_lines = [
                (f"ro.adisil.os.version={args.os_version}" if l.startswith("ro.adisil.os.version=") else l)
                for l in sprop
            ]
            if not any(l.startswith("ro.adisil.os.version=") for l in new_lines):
                new_lines.append(f"ro.adisil.os.version={args.os_version}")
            sp_tmp = os.path.join(work, "build.prop")
            with open(sp_tmp, "w") as f: f.write("\n".join(new_lines) + "\n")
            sys_cmds.extend([
                'rm "/system/build.prop"',
                f'write "{sp_tmp}" "/system/build.prop"',
                'set_inode_field "/system/build.prop" mode 0100600',
                'set_inode_field "/system/build.prop" uid 0',
                'set_inode_field "/system/build.prop" gid 0',
                f'ea_set -f "{se_file}" "/system/build.prop" security.selinux',
            ])

        if sys_cmds:
            sc_file = os.path.join(work, "sys.cmds")
            with open(sc_file, "w") as f: f.write("\n".join(sys_cmds) + "\n")
            subprocess.run([debugfs, "-w", "-f", sc_file, sys_img], check=True, capture_output=True)
            subprocess.run([e2fsck, "-fy", sys_img], check=False, capture_output=True)

        print("3. Rebuilding sparse super.img and repacking Rockchip RKFW .img ...")
        orig_hdr = bytearray(meta_1mb[0x3000 : 0x3000 + 128])
        e_off, _, e_esz = struct.unpack("<III", orig_hdr[92:104])
        tbl_sz, = struct.unpack("<I", orig_hdr[44:48])
        tables = bytearray(meta_1mb[0x3000 + 128 : 0x3000 + 128 + tbl_sz])

        cur_sec = 2048
        sp_args = [sp_bin, os.path.join(rkfw_dir, "Image/super.img"), str(tblks), os.path.join(work, "meta.bin")]
        for i, pname in enumerate(part_order):
            pp = os.path.join(pdir, f"{pname}.img")
            nsec = os.path.getsize(pp) // 512
            struct.pack_into("<QIQI", tables, e_off + i * e_esz, nsec, 0, cur_sec, 0)
            sp_args.extend([pp, str((cur_sec * 512) // 4096)])
            cur_sec = ((cur_sec + nsec + 2047) // 2048) * 2048

        orig_hdr[12:44] = b"\x00" * 32
        orig_hdr[48:80] = hashlib.sha256(tables).digest()
        orig_hdr[12:44] = hashlib.sha256(orig_hdr).digest()
        slot_blob = bytes(orig_hdr + tables)
        for off in (0x3000, 0x13000, 0x23000, 0x33000):
            meta_1mb[off : off + 0x1000] = slot_blob + b"\x00" * (0x1000 - len(slot_blob))
        with open(os.path.join(work, "meta.bin"), "wb") as mf: mf.write(meta_1mb)
        subprocess.run(sp_args, check=True)

        cur_pos = 0x800
        plan = []
        for i in range(nparts):
            eo = 0x8c + i * 112
            ent = rkaf_hdr[eo : eo + 112]
            fname = bytes(ent[32:92]).split(b"\x00")[0].decode()
            nand_sz, _, nand_addr, _, _ = struct.unpack("<IIIII", ent[92:112])
            fp = os.path.join(rkfw_dir, fname)
            fsz = os.path.getsize(fp)
            pblks = (fsz + 0x7ff) // 0x800
            struct.pack_into("<IIIII", rkaf_hdr, eo + 92, nand_sz, cur_pos, nand_addr, pblks, fsz)
            plan.append((fp, fsz, pblks * 0x800))
            cur_pos += pblks * 0x800

        rkaf_len = cur_pos
        struct.pack_into("<I", rkaf_hdr, 4, rkaf_len)
        struct.pack_into("<I", rkfw_hdr, 37, rkaf_len + 4)

        with open(out_img, "wb") as out:
            out.write(rkfw_hdr); out.write(boot_loader); out.write(rkaf_hdr)
            for fp, fsz, pbytes in plan:
                with open(fp, "rb") as pf:
                    rem = fsz
                    while rem > 0:
                        c = pf.read(min(rem, 16 * 1024 * 1024)); out.write(c); rem -= len(c)
                if pbytes > fsz: out.write(b"\x00" * (pbytes - fsz))

        subprocess.run([rk_bin, out_img, str(fw_off), str(rkaf_len)], check=True)
        md5 = hashlib.md5()
        with open(out_img, "rb") as f:
            while True:
                c = f.read(32 * 1024 * 1024)
                if not c: break
                md5.update(c)
        with open(out_img, "ab") as f:
            f.write(md5.hexdigest().encode("ascii"))

        print(f"✔ Built flashable Rockchip firmware: {out_img} ({os.path.getsize(out_img)/1024/1024:.2f} MB)")
    finally:
        if os.environ.get("ADISIL_KEEP_WORK"):
            print(f"(work dir kept: {work})")
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
