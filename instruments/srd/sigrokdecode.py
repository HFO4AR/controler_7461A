"""`sigrokdecode` 模块的纯 Python 实现（解码器里 `import sigrokdecode as srd` 得到的就是它）。

语义按 DSView 的 libsigrokdecode4DSL（type_decoder.c / instance.c）实现：
- self.matched 是整数位掩码（第 j 个条件满足则 bit j 置 1），不是元组；
- wait() 的条件：通道号 → 'h' 'l' 'r' 'f' 'e' 'n'，以及 {'skip': n}；
  列表中多个字典为“或”，同一字典内各项为“与”；无条件的 wait() 返回下一个采样
  （首次调用返回采样 0）；
- 未连接的可选通道读数为 0xff；
- 采样跑完仍未满足条件时，wait() 抛出 TerminateDecoding 结束 decode()。

实际的数据访问、注解收集与堆叠转发由 engine 中的运行时对象完成，本模块只做转发。
"""

OUTPUT_ANN = 0
OUTPUT_PYTHON = 1
OUTPUT_BINARY = 2
OUTPUT_META = 3
OUTPUT_LOGIC = 4          # 上游 sigrok 的逻辑输出（DSView 没有）：接受但不显示
SRD_CONF_SAMPLERATE = 10000

API_VERSION = 3


class TerminateDecoding(BaseException):
    """数据结束或被中止：不继承 Exception，避免被解码器里的 `except Exception` 吞掉。"""


class Decoder:
    """协议解码器基类。实例由引擎创建，并在调用 __init__ 之前注入 `_srd_rt` 运行时。"""

    _srd_rt = None
    samplenum = 0
    matched = 0

    def register(self, output_type, proto_id=None, meta=None):
        rt = self._srd_rt
        if rt is None:
            raise RuntimeError("解码器运行时尚未就绪")
        return rt.register(output_type, proto_id, meta)

    def put(self, startsample, endsample, output_id, data):
        self._srd_rt.put(startsample, endsample, output_id, data)

    def wait(self, conds=None):
        return self._srd_rt.wait(conds)

    def has_channel(self, index):
        return self._srd_rt.has_channel(index)

    # DSView 扩展：解码器可调用 self.printlog() 输出调试信息
    def printlog(self, msg):
        self._srd_rt.log(str(msg))
