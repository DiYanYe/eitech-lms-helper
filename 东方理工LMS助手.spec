from pathlib import Path
from shutil import copy2
from PyInstaller.utils.hooks import collect_all

name = '东方理工LMS助手'
guide = '使用说明.txt'
datas, binaries, hidden = collect_all('DrissionPage')
a = Analysis(['app/ui/main.py'], pathex=[SPECPATH], binaries=binaries, hiddenimports=hidden,
             datas=[('assets', 'assets'), (guide, '.')] + datas, excludes=['tkinter'])
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=name,
          upx=False, console=False, icon='assets/logo.ico')
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name=name)
copy2(Path(SPECPATH) / guide, Path(DISTPATH) / name / guide)
