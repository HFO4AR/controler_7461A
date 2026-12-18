"""测试用的合成逻辑信号（按协议时序生成跳变点列表）。"""


class Wave:
    def __init__(self, samplerate, idle):
        self.sr = float(samplerate)
        self.t = 0.0
        self.init = list(idle)
        self.levels = list(idle)
        self.edges = [[] for _ in idle]

    def set(self, ch, level):
        level = 1 if level else 0
        if level != self.levels[ch]:
            s = int(round(self.t * self.sr))
            e = self.edges[ch]
            if e and e[-1] >= s:          # 同一采样点内来回翻转：撤销上一次
                e.pop()
            else:
                e.append(s)
            self.levels[ch] = level

    def hold(self, dt):
        self.t += dt

    @property
    def samples(self):
        return int(round(self.t * self.sr)) + 1

    def channels(self):
        return {i: (self.init[i], self.edges[i]) for i in range(len(self.init))}


def uart(data: bytes, baud=115200, sr=4e6, gap_bits=2):
    w = Wave(sr, [1])
    bt = 1.0 / baud
    w.hold(10 * bt)
    for b in data:
        w.set(0, 0); w.hold(bt)
        for i in range(8):
            w.set(0, (b >> i) & 1); w.hold(bt)
        w.set(0, 1); w.hold(bt * (1 + gap_bits))
    w.hold(10 * bt)
    return w


def i2c(transactions, sr=4e6, freq=100e3):
    """transactions: [(addr7, rw, [bytes]), ...]，rw=1 读；每个字节都 ACK（读的最后一个 NACK）。"""
    w = Wave(sr, [1, 1])   # 0=SCL 1=SDA
    q = 1.0 / freq / 4
    w.hold(8 * q)

    def bit(v):
        w.set(1, v); w.hold(q); w.set(0, 1); w.hold(2 * q); w.set(0, 0); w.hold(q)

    for addr, rw, data in transactions:
        w.set(1, 1); w.hold(q); w.set(0, 1); w.hold(q)
        w.set(1, 0); w.hold(q); w.set(0, 0); w.hold(q)        # START
        byte = (addr << 1) | rw
        for i in range(7, -1, -1):
            bit((byte >> i) & 1)
        bit(0)                                                 # ACK
        for k, b in enumerate(data):
            for i in range(7, -1, -1):
                bit((b >> i) & 1)
            bit(1 if (rw and k == len(data) - 1) else 0)
        w.set(1, 0); w.hold(q); w.set(0, 1); w.hold(q); w.set(1, 1); w.hold(4 * q)   # STOP
    return w


def spi(mosi: bytes, miso: bytes, sr=8e6, freq=1e6):
    """模式 0，MSB 先：0=CLK 1=MOSI 2=MISO 3=CS"""
    w = Wave(sr, [0, 0, 0, 1])
    h = 0.5 / freq
    w.hold(4 * h); w.set(3, 0); w.hold(2 * h)
    for a, b in zip(mosi, miso):
        for i in range(7, -1, -1):
            w.set(1, (a >> i) & 1); w.set(2, (b >> i) & 1); w.hold(h)
            w.set(0, 1); w.hold(h); w.set(0, 0)
        w.hold(2 * h)
    w.set(3, 1); w.hold(4 * h)
    return w


def _crc15(bits):
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def can(frames, bitrate=500e3, sr=8e6):
    """标准帧：frames=[(id11, bytes)]；接收方 ACK 显性。0=CAN_RX（隐性=1）"""
    w = Wave(sr, [1])
    bt = 1.0 / bitrate
    w.hold(20 * bt)
    for ident, data in frames:
        bits = [0] + [(ident >> i) & 1 for i in range(10, -1, -1)] + [0, 0, 0]
        bits += [(len(data) >> i) & 1 for i in range(3, -1, -1)]
        for b in data:
            bits += [(b >> i) & 1 for i in range(7, -1, -1)]
        crc = _crc15(bits)
        bits += [(crc >> i) & 1 for i in range(14, -1, -1)]
        stuffed, run, last = [], 0, None
        for b in bits:
            stuffed.append(b)
            run = run + 1 if b == last else 1
            last = b
            if run == 5:
                stuffed.append(1 - b)
                last, run = 1 - b, 1
        tail = [1, 0, 1] + [1] * 7 + [1] * 3     # CRC 界定、ACK、ACK 界定、EOF、帧间隔
        for b in stuffed + tail:
            w.set(0, b); w.hold(bt)
    w.hold(10 * bt)
    return w


def onewire(rom_cmd: int, data: bytes, sr=2e6):
    """复位 + 应答 + 命令字节 + 数据字节（都由主机写）。0=OWR"""
    w = Wave(sr, [1])
    us = 1e-6
    w.hold(100 * us)
    w.set(0, 0); w.hold(480 * us); w.set(0, 1); w.hold(30 * us)
    w.set(0, 0); w.hold(120 * us); w.set(0, 1); w.hold(420 * us)    # 应答脉冲（之后留足恢复时间）
    for byte in [rom_cmd] + list(data):
        for i in range(8):
            if (byte >> i) & 1:
                w.set(0, 0); w.hold(6 * us); w.set(0, 1); w.hold(64 * us)
            else:
                w.set(0, 0); w.hold(60 * us); w.set(0, 1); w.hold(10 * us)
    w.hold(200 * us)
    return w


def nec(addr: int, cmd: int, sr=1e6):
    """红外接收头输出（低电平有效）。0=IR"""
    w = Wave(sr, [1])
    us = 1e-6
    w.hold(5000 * us)
    w.set(0, 0); w.hold(9000 * us); w.set(0, 1); w.hold(4500 * us)
    for byte in (addr, addr ^ 0xFF, cmd, cmd ^ 0xFF):
        for i in range(8):
            w.set(0, 0); w.hold(562.5 * us); w.set(0, 1)
            w.hold((1687.5 if (byte >> i) & 1 else 562.5) * us)
    w.set(0, 0); w.hold(562.5 * us); w.set(0, 1); w.hold(20000 * us)
    return w


def pwm(freq=1000, duty=0.3, periods=10, sr=1e6):
    w = Wave(sr, [0])
    p = 1.0 / freq
    w.hold(p / 2)
    for _ in range(periods):
        w.set(0, 1); w.hold(p * duty); w.set(0, 0); w.hold(p * (1 - duty))
    return w


def ws2812(colors, sr=20e6):
    """colors=[(r, g, b)]，按 GRB 顺序发送。0=DIN"""
    w = Wave(sr, [0])
    w.hold(60e-6)
    for r, g, b in colors:
        v = (g << 16) | (r << 8) | b
        for i in range(23, -1, -1):
            if (v >> i) & 1:
                w.set(0, 1); w.hold(0.8e-6); w.set(0, 0); w.hold(0.45e-6)
            else:
                w.set(0, 1); w.hold(0.4e-6); w.set(0, 0); w.hold(0.85e-6)
    w.hold(80e-6)
    return w


def i2s(samples, bits=16, sr=8e6, bclk=1e6):
    """标准 I2S（WS 比 MSB 提前一个 BCLK 变化，WS=0 左声道）：0=SCK 1=WS 2=SD"""
    w = Wave(sr, [0, 1, 0])
    h = 0.5 / bclk
    stream = [(1, 0)]          # 先发一个右声道的填充位，让 WS 在第一个字之前跳变
    for left, right in samples:
        for ws, val in ((0, left), (1, right)):
            for i in range(bits - 1, -1, -1):
                stream.append((ws, (val >> i) & 1))
    stream.append((0, 0))
    w.hold(4 * h)
    for k, (ws, bit) in enumerate(stream):
        nxt_ws = stream[k + 1][0] if k + 1 < len(stream) else ws
        w.set(1, nxt_ws if k + 1 < len(stream) else ws)
        w.set(2, bit)
        w.hold(h); w.set(0, 1); w.hold(h); w.set(0, 0)
    w.hold(8 * h)
    return w
