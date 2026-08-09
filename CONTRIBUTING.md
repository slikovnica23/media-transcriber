# 参与开发

## 本地开发

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

## 提交前检查

```powershell
python -m unittest discover -s tests -v
python -m py_compile media_transcriber.py media_transcriber_gui.py model_manager.py
```

不要提交 `.venv`、`models`、`dist`、`build` 或个人设置文件。模型应通过文档说明、首次下载或单独的发布资源提供。
