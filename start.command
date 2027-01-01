#!/bin/bash
set -e
cd "$(dirname "$0")"
trap 'echo "启动失败，请检查 Python 3.9–3.12 和网络。按回车退出"; read -r' ERR
if [ ! -x .venv-track/bin/python ]; then python3 -m venv .venv-track; fi
if ! cmp -s requirements.txt .venv-track/installed.txt || ! .venv-track/bin/python -c 'import cv2, flask, numpy, supervision, onnxruntime' 2>/dev/null; then
  .venv-track/bin/python -m pip install -r requirements.txt
  cp requirements.txt .venv-track/installed.txt
fi
echo '浏览器访问 http://127.0.0.1:8765 ，按 Control+C 停止'
.venv-track/bin/python app.py
