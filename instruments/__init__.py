"""调试中心的多仪器驱动包。

- transport：SCPI 传输层（LAN 原始套接字 / Linux USBTMC / USB 设备发现）
- base：仪器基类（连接状态、命令锁、SCPI 终端日志）
- sds800x：鼎阳 SDS800X HD 系列示波器（SDS824X HD）
- dg1022u：普源 RIGOL DG1022U 函数/任意波形发生器
- logic：逻辑分析仪（sigrok 后端 / 文件导入 / 模拟）与协议解码
- bench：模拟器共用的“虚拟实验台”，把信号源输出接到示波器/逻辑分析仪输入
- waveform：波形测量算法（软件测量、单频 DFT 幅相）
- joint：多仪器联合测量任务
"""
