# bilidown

SUSA Toolbox 的一个小工具：把 B 站的视频、番剧、合集下载到本地，默认取账号可用的最高画质。

![界面](docs/screenshot.png)

## 能做什么

- **链接识别**：单视频、分 P、UGC 合集、番剧（`ep` / `ss`）、`b23.tv` 短链，粘贴即解析
- **扫码登录**：站内扫码，凭证用 Windows DPAPI 加密保存在本机，不上传任何地方
- **画质取最高**：按账号实际权限取档（大会员可到 4K / HDR / 1080P60），档位以接口实有为准，不虚标
- **逐集选画质**：每集一个下拉，也可以整列统一设置；已单独指定过的行不会被统一设置覆盖
- **断点续传**：4 段并发、每段 4 MB 独立落盘，暂停后接着下，不重下已完成的部分
- **自动合并**：音视频分离下载完用 ffmpeg 合并，可选 `mp4` / `mkv`
- **封面另存**：可选保存 `cover.png`
- **会员内容识别**：会员锁的集标出「仅大会员」不下单；未解锁的 60 秒试看片段不会被当成正片保存

## 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10 / 11 |
| Python | 3.9 及以上 |
| ffmpeg | 需要在 `PATH` 里，或用环境变量 `BILIDOWN_FFMPEG` 指定路径 |

`ffmpeg` 只在合并音视频、转封面 png 时用到；缺了不影响解析和下载，只会在合并那一步报错。

## 装进 SUSA Toolbox

把本仓库 `src/` 目录**整个**复制到工具箱的 `tools/bilidown/`，最终结构是：

```
<Susa Toolbox>/tools/bilidown/
├── tool.json
├── run.bat
├── server.py
├── core/
├── static/
├── assets/
└── vendor/
```

工具箱里显示的名字取自 `tool.json` 的 `name` 字段，当前是 `bilidown`。

## 不装工具箱，直接跑

```
cd src
python server.py
```

进程会往 stdout 打一行 `PORT=12345`，浏览器打开 `http://127.0.0.1:12345` 就是界面。

关掉窗口或结束进程即退出。

## 目录结构

```
src/
├── tool.json          工具箱清单：id / name / entry / version / icon
├── run.bat            启动脚本（chcp 65001 后拉起 server.py）
├── server.py          HTTP 服务：静态文件 + /api/* 接口
├── core/
│   ├── api.py         B 站接口层：统一 UA/Referer、每线程独立 Session、-412 退避
│   ├── parse.py       链接识别、三种形态归一、番剧清洗排序、画质探测
│   ├── auth.py        扫码登录、DPAPI 加密存取凭证
│   ├── downloader.py  下载引擎：分段并发、续传、合并、封面
│   └── settings.py    本机小配置（保存路径等）
├── static/            界面：index.html / style.css / app.js，无框架
├── assets/            icon.png / folder.png
└── vendor/qrcode/     二维码生成（BSD，见该目录 LICENSE）
```

## 运行时数据放在哪

都在 `%LOCALAPPDATA%\bilidown\`，不进仓库、不进程序目录：

| 文件 | 内容 |
|---|---|
| `auth.enc` | 登录凭证，Windows DPAPI 加密，换机器或换 Windows 用户都解不开 |
| `settings.json` | 上次用的保存路径等 |

下载的临时分片放在保存目录下的 `.bilidown_tmp/`，单集合并成功即删。

## 已知限制

- 大会员内容需要账号本身有大会员，工具不做任何绕过
- 番剧的「预告」条目会和正片重名，已按「同集号保留非预告」处理；个别区可能有例外
- 断点续传的粒度是 4 MB 分段，暂停时最多损失一个分段
- 未登录状态下画质封顶 480P，这是平台限制
- 只在 Windows 上验证过（DPAPI、`os.startfile`、目录选择器都用到了 Win32）

## 第三方

| 组件 | 许可 | 说明 |
|---|---|---|
| [qrcode](https://github.com/lincolnloop/python-qrcode) | BSD-3-Clause | 已放在 `src/vendor/qrcode/`，见该目录 `LICENSE` |
| ffmpeg | LGPL / GPL | 外部依赖，未打包 |

## 免责

仅供个人学习与备份自己有权访问的内容使用。请遵守 B 站用户协议与相关著作权法规，不要用于传播或商业用途。

## License

[MIT](LICENSE)
