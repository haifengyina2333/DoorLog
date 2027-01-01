#!/bin/bash
set -e
cd "$(dirname "$0")"
trap 'echo "启动失败，请检查 Python 3 和网络。按回车退出"; read -r' ERR
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
if ! .venv/bin/python -c 'import cv2, flask, numpy' 2>/dev/null; then
  .venv/bin/python -m pip install 'Flask>=3,<4' 'opencv-python-headless>=4.10,<5' numpy
fi
echo '浏览器访问 http://127.0.0.1:8765 ，按 Control+C 停止'
.venv/bin/python app.py
