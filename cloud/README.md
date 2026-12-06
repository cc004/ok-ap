# ok-ap 官方云游戏窗口

云模式使用 ok-script 的浏览器后端。它在专用的 Microsoft Edge 窗口中打开官网大厅，从 WebRTC 串流取得游戏画面，并为现有任务提供 1920 × 1080 的游戏坐标。[官方云游戏](https://azurpromilia.manjuu.com/cloudgame/play)

## 从源码启动

1. 在 Windows x64 上准备 Python 3.12、uv 和 Microsoft Edge。
2. 双击仓库根目录的 `start_cloud.cmd`。启动器按 `uv.lock` 安装 Python 依赖，专用浏览器和 ok-ap 控制面板会最小化到任务栏。
3. 手动打开新建的 Edge 窗口，登录官网并点击「开始游戏」或「继续游戏」。排队结束后，点击游戏内的「开始旅程」。
4. 等角色、队伍和小地图出现，再从任务栏打开「ok-ap · 云游戏」选择任务。运行时可以最小化游戏窗口。结束使用时，在官网悬浮菜单选择「退出游戏」以结束串流计时。

浏览器默认在 `cache/playwright/` 保存自己的登录状态，云模式的任务设置保存在 `configs/cloud/`。可以用 `.\start_cloud.cmd --profile <目录>` 指定另一个专用浏览器目录。

## 取帧诊断

运行以下命令后，手动从任务栏打开云窗口并进入游戏。读到第一帧有内容的 1080p 图像后，诊断程序会显示分辨率并关闭本地窗口。已登录的账号可以额外指定 `--enter`，自动点击官网大厅的「继续游戏」。大厅显示「开始游戏」时，需手动开启串流。

```powershell
.\start_cloud.cmd --check --timeout 180
```

诊断窗口关闭后，重新运行 `.\start_cloud.cmd`。如果诊断时指定了 `--profile`，请沿用同一目录。打开任务栏中的云游戏窗口，在官网大厅点击「继续游戏」恢复仍在进行的会话。要结束串流计时，打开游戏画面上的官网悬浮菜单，选择「退出游戏」并确认。

## 实现与兼容范围

- `cloud/browser.py` 复用 ok-script 的视频轨道识别、WebRTC 取帧和图像转换。路线只接收官网游戏元素上能够确认在最近 650 毫秒内更新过的帧。官网大厅、排队页或已停更的串流都会等待下一帧。页面留边时，画面裁剪与输入按同一个游戏矩形换算。
- 专用浏览器用 Playwright 私有管道启动。ok-script 的 WebRTC 接收器在本机回环地址接收图像。新版 Edge 使用官网来源的回环网络权限。网站菜单等覆盖在视频上的网页元素只在浏览器窗口中显示。
- `src/interaction/cloud_game.py` 为路线提供键鼠、长按和相对转向。适配层在浏览器投递输入时核对目标，并跟踪松键回执。关闭云设备只关闭本次启动的专用浏览器。
- `main_cloud.py` 和 `cloud/launcher.py` 在专用进程中注册云设备，复用现有的任务、OCR 和模板。依赖系统物理 Shift 钩子的「自动冲刺」在该模式下隐藏。部分小游戏仍要求手动切到游戏窗口。账号登录或切换在官网窗口内完成。
- `cloud/route.py` 在云模式处理串流延迟造成的路点偏差，并通过游戏 HUD 确认需要起飞的坐骑状态。原生客户端继续使用 `main.py` 入口。

## 本机回归测试

使用 Windows 桌面和已安装的 Edge 运行下列命令。浏览器测试使用临时配置和本地生成的视频，验证最小化取帧、后台键鼠和模拟路段。官网登录与真实地图路线需要另行验证。

```powershell
$env:OK_AP_CLOUD_TEST = "1"
uv run --locked python -m unittest discover -s tests -p test_cloud_browser.py
```
