"""用 Pillow 将 logo 转为 Windows 多尺寸图标。"""
from pathlib import Path
from PIL import Image

SRC = Path(__file__).resolve().parents[1] / "assets/logo.png"
DST = SRC.with_suffix(".ico")
SIZES = (16, 24, 32, 48, 64, 128, 256)


def main():
    if not SRC.exists():
        print(f"[make_ico] 未找到源图 {SRC}")
        return 1
    with Image.open(SRC) as img:
        img.convert("RGBA").save(DST, sizes=[(s, s) for s in SIZES])
    print(f"[make_ico] 已生成 {DST}（{DST.stat().st_size / 1024:.0f} KB，尺寸 {SIZES}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
