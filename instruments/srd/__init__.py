"""协议解码引擎：用纯 Python 实现 libsigrokdecode 的 `sigrokdecode` 模块接口，
直接运行 DSView（libsigrokdecode4DSL）/ sigrok 的 Python 协议解码器。

- sigrokdecode.py：解码器基类 Decoder 与常量（OUTPUT_ANN 等），按 DSView 语义实现 wait()/put()
- loader.py：查找并逐个加载解码器包（失败的单独跳过并记录原因）
- engine.py：对外接口 available() / list_decoders() / get_decoder() / run()

解码器源码不随本项目分发：运行 tools/fetch_dsview.sh（或设置环境变量 SRD_DECODERS_DIR）
后放在 third_party/DSView/libsigrokdecode4DSL/decoders；也会尝试系统安装的 sigrok 解码器目录。
"""
