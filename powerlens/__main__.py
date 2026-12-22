"""支持 `python -m powerlens`，同时也是 PyInstaller 的入口脚本。

这里必须用绝对导入：PyInstaller 会把本文件当作顶层 __main__ 执行，
相对导入（from .cli import main）会因缺少父包而失败。
"""
from powerlens.cli import main

raise SystemExit(main())
