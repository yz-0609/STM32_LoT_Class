# 云岚环境监控中枢 · STM32 与 OneNET 物联网课设

开发板每隔约 5 秒读取 DHT11 温湿度，通过 ESP8266 将读数上传至 OneNET。打开 Web 控制台可以查看当前读数和最近 15、30 或 60 分钟的曲线，也可以分别控制红、绿、蓝三路板载 LED，切换蜂鸣器模式，或调整温湿度报警区间。

![模拟模式下的桌面控制台，展示温湿度曲线、设备开关和报警阈值](docs/dashboard.png)

## 微信小程序

在手机上查看温湿度、采样时间和最近 15、30 或 60 分钟的趋势，也可以控制三路板载 LED、切换蜂鸣器模式和设置温湿度报警上下限。小程序与 Web 控制台共用 FastAPI 后端。导入项目和扫码调试见[小程序运行说明](miniprogram/README.md)。

<img src="docs/miniprogram.png" width="390" alt="微信小程序界面预览，展示温湿度读数、历史曲线、三路 LED、蜂鸣器和报警阈值">

*根据小程序源码渲染的界面预览，使用模拟数据。*

## 快速体验

在 Windows 上双击项目根目录的 **[启动Web.cmd](启动Web.cmd)**。连到手机热点 `15pm` 时，脚本使用电脑在该热点上的 IPv4 地址启动 FastAPI，并为浏览器和微信小程序配置同一个地址。未检测到该热点时使用本机地址。地址变动后请在微信开发者工具重新编译，手机重新预览。再次双击会复用正在运行的服务。切换网络前，在启动窗口按 Ctrl+C 停止服务，再双击启动。

首次使用请先安装原生 Python 和 Node.js。脚本按需安装依赖，并从 `web-dashboard/.env` 读取 OneNET 配置和服务端口。

Windows 上准备原生 Python 3.10+ 和 Node.js 20+。从仓库根目录在 PowerShell 中运行以下命令。首次安装会根据模板生成本地配置，默认以模拟数据运行，离线于 OneNET 也能体验完整控制流程。

```powershell
cd web-dashboard
powershell -ExecutionPolicy Bypass -File .\setup.ps1
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

打开[本机控制台](http://127.0.0.1:8000/)即可体验，按 Ctrl+C 停止服务。FastAPI 同时提供前端页面和[交互式 API 文档](http://127.0.0.1:8000/api/docs)。服务默认仅监听本机，当前控制接口没有登录校验，公网演示的访问控制见 [Web 部署说明](web-dashboard/README.md#10-安全与公网演示建议)。

## 系统如何工作

| 方向 | 数据流 |
| --- | --- |
| 上报 | DHT11 → STM32F407 → ESP8266 → OneNET MQTT / OneJSON → FastAPI 查询属性 → Web 控制台和微信小程序 |
| 下发 | Web 控制台或微信小程序 → FastAPI → OneNET 设置属性 → 设备执行 → MQTT 回执与属性回报 → 页面确认 |

页面每 5 秒查询一次最新属性。任一属性在最近 30 秒内上报，页面即可显示 `live`。DHT11 读取失败时，固件仍会上报温度上限和三路 LED 状态，所以排查传感器时应同时核对温湿度读数各自的时间戳和串口日志。

LED 指令只下发一次。收到设备成功回执后，后端在约 3.5 秒内最多查询 4 次属性，仍未匹配时由客户端继续核对。固件在状态变化后立即回报，并在每 5 秒的常规上报中附带三路 LED 状态。

点击 LED 开关后，页面会核对设备回执和最新属性。自动报警模式下，温湿度超出设定区间会触发蜂鸣器，有效读数回到区间内后解除报警。

| 物模型属性 | 用途 |
| --- | --- |
| `CurrentTemperature`、`CurrentHumidity` | 实测温度（°C）和相对湿度（%RH） |
| `led_1`、`led_2`、`led_3` | 红、绿、蓝三路独立开关 |
| `buzzer_mode`、`buzzer_active` | 模式 0 关闭、1 强制开启、2 自动报警；实际鸣响状态由设备回报 |
| `temp_min`、`temp_threshold` | 温度下限和上限，可设 0–50 °C |
| `humidity_min`、`humidity_max` | 湿度下限和上限，可设 0–100 %RH |

## 接入自己的开发板

1. **准备 OneNET 产品。** 创建支持 MQTT / OneJSON 的直连设备产品，按[工程物模型](onenet-thing-model.json)配置属性，再添加设备。课程工程使用产品 `86XzdyZ2xJ` 和设备 `stm32f407_01`。复现时，固件与 Web 后端应填写自己有权限访问的同一组产品 ID 和设备名。
2. **配置固件。** 在仓库根目录操作。首次将公开模板复制为本地头文件，按需修改其中的 `ONENET_PRODUCT_ID` 和 `ONENET_DEVICE_NAME`。随后运行脚本，按提示输入 Wi-Fi 名称、密码和 OneNET **设备密钥**。脚本生成 30 天有效的设备 Token，到期后重新运行、构建并烧录。

   ```powershell
   if (!(Test-Path User/onenet/onenet_config.h)) {
       Copy-Item User/onenet/onenet_config.example.h User/onenet/onenet_config.h
   }
   python configure_onenet.py
   ```

3. **构建与烧录。** 准备 CMake 3.20+、Ninja、带 newlib-nano 的 GNU Arm 工具链。命令如下。使用 VS Code 时，连接 DAPLink 后可运行任务 **DAPLink: 构建并烧录 OneNET**（需要 OpenOCD）；使用 Orbit 可按 F5 调试。串口日志通过 USART1 以 115200 波特率输出。更多细节见[固件构建说明](CMAKE_BUILD.md)。

   ```powershell
   cmake -S . -B build-cmake -G Ninja "-DCMAKE_TOOLCHAIN_FILE=cmake/arm-none-eabi-gcc.cmake" -DCMAKE_BUILD_TYPE=Debug
   cmake --build build-cmake
   ```

4. **切换 Web 到真实设备。** 完成上述 Web 安装后，编辑本地 `web-dashboard/.env`，设置 `MOCK_MODE=false`、产品 ID 和设备名。填入拥有读取及设置属性权限的**应用侧凭据**，例如产品级 `ONENET_ACCESS_KEY` 配合 `ONENET_AUTH_RESOURCE=products/<产品ID>`。也可按[配置模板](web-dashboard/.env.example)使用预生成授权串。重启 Web 服务，等到设备上报时间更新、页面显示 `live`，再测试下发。

### 开发板引脚

| 外设 | 本工程使用的 STM32F407ZGT6 引脚 |
| --- | --- |
| DHT11 | PE3 |
| ESP8266（AT 固件） | USART3，PB10 发送、PB11 接收，115200 波特；PE2 使能，PG15 复位 |
| 调试串口 | USART1，PA9 发送、PA10 接收 |
| 红 / 绿 / 蓝 LED | PF6 / PF7 / PF8 |
| 蜂鸣器 | PG7 |

## 验证与项目入口

已有实机联调记录显示，2026-12-01 从 Web 下发红灯开启命令后，设备回执为 `200`，页面读回 `led_1=true`；随后恢复为 `false`。要复现模拟测试或真实红灯测试，可按 [Web 验证说明](web-dashboard/README.md#9-测试与验证记录)操作。

| 路径 | 内容 |
| --- | --- |
| [User](User/) | 固件入口、DHT11、ESP8266、MQTT 组包与属性处理 |
| [Libraries](Libraries/) · [cmake](cmake/) | CMSIS、STM32 标准外设库、启动代码与链接脚本 |
| [web-dashboard/backend](web-dashboard/backend/) | FastAPI、OneNET 客户端、模拟设备与后端测试 |
| [web-dashboard/frontend](web-dashboard/frontend/) | Vue 3 控制台与 ECharts 曲线 |
| [miniprogram](miniprogram/) | 微信小程序监测、控制与真机调试说明 |
| [web-dashboard/e2e](web-dashboard/e2e/) | 浏览器验收和真实设备红灯验证脚本 |
