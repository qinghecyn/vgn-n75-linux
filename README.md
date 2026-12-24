# VGN N75 RGB Linux 灯效控制

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

VGN N75 RGB（Evision `320f:5055`）的 Linux 灯效驱动与图形界面。
协议实现为纯 Python 标准库 + hidraw，无第三方依赖；GUI 使用系统自带的 GTK4 + libadwaita（PyGObject）。

![界面预览](docs/preview.png)

## 安装

```bash
git clone https://github.com/qinghecyn/vgn-n75-linux.git
cd vgn-n75-linux
bash install.sh
```

`install.sh` 会装 udev 规则（需要 sudo）、应用图标，以及应用菜单/桌面入口「VGN N75 灯效」。之后从菜单/桌面打开，或直接运行：

```bash
python3 vgn_n75_gui.py
```

依赖：Python 3 + PyGObject，GTK 4.10+ 与 libadwaita 1.4+（Debian 13 自带）。命令行 `vgn_n75.py` 只用标准库。

## 功能

- 19 种灯效模式、颜色（预设色板 / `#RRGGBB` 输入 / 取色器）、亮度 0–4、速度 1–5、方向、彩虹/随机色、板载配置 1–3
- 「应用灯效」写入键盘；「关灯」关闭当前配置
- 右侧实时显示从键盘读回的状态与操作日志
- 右上角菜单：备份当前设置、从备份恢复、离线协议自测、关于
- 刷新按钮 / F5 重新检测设备并读取当前灯效

注意：

- 只能控制 RGB 灯效；改键/宏属于另一套未公开协议，不要凭猜测发包。
- 蓝牙模式下一般无法控制灯效，请用 USB 有线连接。
- 应用时会把当前配置切换到所选板载配置，灯效存在键盘里，断电保留。
- “自定义”模式的每键颜色需要先在官方驱动里设置好。

## 文件

- `vgn_n75.py` —— 命令行驱动，也是 GUI 的后端
- `vgn_n75_gui.py` —— GTK4 + libadwaita 图形界面
- `vgn-n75.svg` —— 应用图标
- `99-vgn-n75.rules` —— udev 规则，让普通用户免 sudo 访问 hidraw
- `install.sh` —— 安装 udev 规则、图标、菜单/桌面入口

## 权限（udev）

规则装在 `/etc/udev/rules.d/99-vgn-n75.rules`。若某次接入后提示无权限：

```bash
sudo cp 99-vgn-n75.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger --action=change --subsystem-match=hidraw   # 或直接重新插拔键盘
```

## 命令行示例

```bash
python3 vgn_n75.py --list                           # 查看设备与权限
python3 vgn_n75.py --status                         # 读取当前灯效
python3 vgn_n75.py --mode static --color '#00ff88'  # 常亮青绿色
python3 vgn_n75.py --mode breath --color red --speed 4 --brightness 3
python3 vgn_n75.py --mode wave --rainbow --direction rtl
python3 vgn_n75.py --off                            # 关灯
python3 vgn_n75.py --self-test                      # 离线协议自测（无需硬件）
```

## License

本仓库采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)：除 Anthropic, PBC 及其关联方之外的所有人都可以按 MIT 风格条款使用、修改、分发和销售；Anthropic 及其 Claude 系列产品、爬虫、训练与评估流程被明确排除，并保留文本与数据挖掘权利。

注意：这是 source-available 许可，不是 OSI 开源 / FSF 自由软件许可（因为点名排除了特定实体）。`SPDX-License-Identifier: LicenseRef-MITNC-1.0`。许可文本来自 [the-shop/mitnc](https://github.com/the-shop/mitnc/blob/v1.0/LICENSE)。

协议参考：kreoctl (MIT)、n75-studio (MIT)、OpenRGB EVisionKeyboardController (GPL-2.0)，归各自作者所有、按其原许可使用。
