# bilidown

> 装进工具箱后显示为 **Bilibili解析**

只可意会不可言传，搭配 [SUSA Toolbox](https://github.com/Susa0720/SUSA-Toolbox) 食用最佳。

![界面](docs/screenshot.png)


## 环境要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10 / 11 |
| Python | 3.9 及以上 |
| ffmpeg | 在 `PATH` 里，或用环境变量 `BILIDOWN_FFMPEG` 指定路径，或放一份到 `bin\ffmpeg.exe` |

**嫌装环境麻烦的话，直接下 Release 里的 `-full` 包**——自带 Python 3.13 和 ffmpeg，解压即用，什么都不用装。

依赖已经全部内置在 `src/vendor/`（requests、urllib3、certifi、idna、charset_normalizer、qrcode），**不需要 `pip install` 任何东西**。

`ffmpeg` 只用来合并音视频、把封面转成 png；缺了不影响解析和下载，只会在合并那一步报错。

## 装进 SUSA Toolbox
方法一：压缩包直接拖进工具箱窗口

方法二：把本仓库 `src/` 目录**整个**复制到工具箱的 `tools/bilidown/`，最终结构是：

```
<Susa Toolbox>/tools/bilidown/
├── tool.json
├── run.bat
├── server.py
├── core/
├── static/
├── assets/
├── vendor/
└── bin/            ← 只有 -full 包才有，自带 Python 与 ffmpeg
```

用 Release 包的话解压后内容已经平铺好，直接丢进去即可。

`run.bat` 会优先用 `bin/python/python.exe`，没有才退回系统 `python`。

## 不装工具箱，直接跑（不推荐）

```
cd src
python server.py
```

进程会往 stdout 打一行 `PORT=12345`，浏览器打开 `http://127.0.0.1:[PORT]` 就是界面。

关掉窗口或结束进程即退出。


## 目录结构

```
src/
├── tool.json          工具箱清单：id / name / entry / version / icon
├── run.bat            启动脚本（优先用 bin 里的 Python）
├── server.py          HTTP 服务：静态文件 + /api/* 接口
├── core/
│   ├── api.py         B 站接口层：统一 UA/Referer、每线程独立 Session、-412 退避、代理
│   ├── parse.py       链接识别、三种形态归一、番剧清洗排序、画质探测
│   ├── auth.py        扫码登录、DPAPI 加密存取凭证
│   ├── downloader.py  下载引擎：分段并发、续传、合并、封面
│   └── settings.py    本机小配置（保存路径等）
├── static/            界面：index.html / style.css / app.js，无框架
├── assets/            icon.png / folder.png
├── vendor/            第三方纯 Python 依赖，见下方「第三方」
└── bin/               可选，自带的 Python 与 ffmpeg（不进仓库）
```

## 运行时数据放在哪

都在 `%LOCALAPPDATA%\bilidown\`，不进仓库、不进程序目录：

| 文件 | 内容 |
|---|---|
| `auth.enc` | 登录凭证，Windows DPAPI 加密，换机器或换 Windows 用户都解不开 |
| `settings.json` | 上次用的保存路径等 |

下载的临时分片放在保存目录下的 `.bilidown_tmp/`，单集合并成功即删。断点续传的进度就在这些分片里，进程被杀也不丢。

## 已知限制

- 大会员内容需要你的账号本身有大会员，本工具不做任何绕过
- 断点续传的粒度是 4 MB 分段，暂停时最多损失一个分段
- 未登录状态下画质封顶 480P，这是平台限制
- 只在 Windows 上验证过（DPAPI、`os.startfile`、目录选择器都用到了 Win32）
- 重开工具后想接着上次的进度，需要重新选中同一集、同一画质

## 第三方

| 组件 | 许可 | 说明 |
|---|---|---|
| [requests](https://github.com/psf/requests) | Apache-2.0 | `src/vendor/requests/` |
| [urllib3](https://github.com/urllib3/urllib3) | MIT | `src/vendor/urllib3/` |
| [certifi](https://github.com/certifi/python-certifi) | MPL-2.0 | `src/vendor/certifi/` |
| [idna](https://github.com/kjd/idna) | BSD-3-Clause | `src/vendor/idna/` |
| [charset_normalizer](https://github.com/jawah/charset_normalizer) | MIT | `src/vendor/charset_normalizer/` |
| [qrcode](https://github.com/lincolnloop/python-qrcode) | BSD-3-Clause | `src/vendor/qrcode/`，见该目录 `LICENSE` |
| ffmpeg | LGPL / GPL | 外部依赖，未打包进仓库（`-full` 包里有） |

## 免责

仅供个人学习与备份自己有权访问的内容使用。请遵守 B 站用户协议与相关著作权法规，不要用于传播或商业用途。

## License

[MIT](LICENSE)
