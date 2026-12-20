# 第三方声明

插件本身采用 [Apache-2.0](../LICENSE)。[NOTICE](../NOTICE) 保留以下固定版本的完整版权、许可和上游声明，并单列本项目改动。上游声明中的路径、组件和许可证文件指向其自身项目，不是本 ZIP 的文件清单。

`httpx[socks]` 引入 `socksio`，WebSocket SOCKS 代理使用 `python-socks[asyncio]`，均由用户环境安装，未复制依赖源码。依赖范围见 [requirements.txt](../requirements.txt)，具体版本及许可以安装的各自发行包为准。

Beeper `chatgpt-dots`（AGPL-3.0，`d8ae68f10f7d308bf11ef45f010650cc317ce94a`）用于核对主 Dot 发现及房间校验的报文字段，以及 `elicitation` 和 `option_picker` 行为，不打包其源码。协议假设及待测项见[协议矩阵](PROTOCOL_MATRIX.md)。

协议参考：AndreLYL/wechat2dot `e850872bb861e8e4242b2b99117597e8c2bbe052`。此处按公开报文重写为异步 HTTPX、WebSocket 和独立凭据实现，未集成其微信、音频、二维码、MCP 或隧道组件。Beeper 仅作行为参考，无 AGPL 源码。AstrBot 由宿主提供；运行依赖 httpx（BSD-3-Clause）、其传递依赖 httpcore（BSD-3-Clause）和 websockets（BSD-3-Clause）由安装器单独安装，不打包分发。

## wechat2dot LICENSE

MIT License

Copyright (c) 2026 wechat2dot contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## wechat2dot NOTICE.txt

```text
wechat2dot includes code and tests derived from:
  cd233ljx/wechat-dot-bridge
  https://github.com/cd233ljx/wechat-dot-bridge
  Revision: 67c726e15ae2de8b60d293d6f5e81107bd0b6ebc
  Copyright (c) 2026 cd233
  License: MIT, preserved in licenses/upstream-bridge-MIT.txt

The original bridge incorporates Tencent/openclaw-weixin protocol and media
work and silk-wasm support. Their MIT notices are preserved under licenses/.
Tencent reference revision: 24de5c9eb0dd5e595d7e2d090ed8a3f82870d42c;
the Markdown filter is copied from that reference. The same file at Tencent
revision ffc7ae1 (src/messaging/markdown-filter.ts) is the MIT source for
wechat2dot/sync/markdown_filter.py. Its Git blob is
52c1d4f00ec0e31862c0259b0e1ec3ec13c7d6c8. The optional audio helper
uses silk-wasm 3.7.1. Runtime dependencies are installed separately with their
distribution notices; FFmpeg is optional and is not bundled in this repository.
OpenAI tunnel-client is a separate user-supplied official binary and is not
bundled here. wechat2dot is an independent community project, not an official
OpenAI or Tencent product.

Native room protocol shapes and interoperability references: Johnnybyzhang/wecom-dot-bridge
(MIT, see licenses/wecom-dot-bridge-MIT.txt) and beeper/chatgpt-dots (architecture
and wire-format reference only). No Beeper source is incorporated.
```
