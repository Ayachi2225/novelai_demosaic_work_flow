# WebWuMa · NovelAI Colorize 批量去码与无缝合成工具

本地运行的 Web 工作台，基于 Python (FastAPI + Pillow + OpenCV) 与原生前端 Canvas，面向批量图片去码补丁制作流程。

## 核心功能

1. **批量导入本地文件夹（支持 Windows / macOS / Linux）**
   - 支持系统原生文件夹选择弹窗、内置目录浏览器（Windows 支持多盘符切换）以及手动粘贴路径，可选递归导入子目录。
   - 除常见扩展名外，还会按文件头自动识别无扩展名图片及常见视觉小说/游戏引擎私有格式：
     - **BGI / Ethornell `CompressedBG` v1**（`CompressedBG___` 文件头，解码 + 无损回编码）
     - **吉里吉里（Kirikiri / KiriKiriZ）`TLG5.0` / `TLG0.0` SDS**（解码 + 无损回编码，保留尾部 tag 元数据）
     - **RPG Maker MV / MZ 加密图片（`.rpgmvp` / `.png_`）**（自动提取密钥解码 + 原密钥无损重加密回编码）
     - **TGA**（`.tga`，解码 + 回编码）及全部常见标准格式（PNG / JPEG / WEBP / BMP / TIFF / GIF，无论有无后缀）
   - 导入时可指定**自定义输出文件夹**；留空则使用默认导出根目录。
   - 自动保存项目进度（缓存在 `.webwuma_data/`），刷新页面不丢失。
2. **多矩形框标注与跳过**
   - 支持单张图片绘制、移动、缩放**多个矩形框**，支持为每个框单独覆盖 `Prompt` 和 `Defry`。
   - 无码图片可一键「跳过」（快捷键 `S`），导出时不会输出跳过的图片。
3. **NovelAI Colorize API 批量生成（支持官方与第三方兼容平台）**
   - 调用 `POST <API节点>/ai/augment-image` (`req_type: "colorize"`)，默认官方 `https://image.novelai.net`，也支持填写第三方兼容平台域名与端口。
   - 自动按 64 的倍数对齐尺寸，默认开启 Opus 免费额度上限（总像素 ≤ 1024×1024）。
   - 支持配置 **HTTP / SOCKS 代理**、候选图数量 $N$、请求间隔（防限流）、中途取消。
4. **挑选、无缝合成预览与复核**
   - **实时合成预览**：支持 `合成预览` / `分屏对比` / `仅原图`，并支持**按住空格键快速对比原图**。
   - **椭圆 / 矩形羽化与三种融合算法**：默认**椭圆羽化**（消除直角框痕），可切换矩形羽化；支持边缘羽化、色调匹配 + 边缘羽化、OpenCV 泊松融合（Poisson Seamless Clone）。
   - **局部蒙版精修**：内置橡皮擦（还原原图）与画笔（恢复 AI），可随时重置蒙版。
   - **复核与重生成**：不满意时可标记「需复核」并写备注，或直接在复核页修改参数「追加生成 / 清空重生成 / 返回重框」。
5. **原格式批量导出**
   - 默认导出到 `output/<输入文件夹名>`，也可在导入时或导出页指定任意输出文件夹。
   - 严格保持原文件名（**无后缀图片导出后仍保持无后缀，方便直接封包**）与原图像格式：
     - 标准格式（PNG / JPEG / WEBP / BMP / TIFF / GIF / TGA）无论有无后缀，均严格按原格式写出（例如无后缀 JPG 仍导出为无后缀 JPG）。
     - 引擎私有格式（BGI `CompressedBG` v1、吉里吉里 `TLG5`/`TLG0`、RPG Maker MV/MZ `RPGMV`）均直接无损**回编码为原引擎二进制格式**（保留原位深、密钥或尾部 tag）。
6. **全局任务监控与自定义外观**
   - 右上角提供全局悬浮任务进度与报错抽屉，无论在标注页、批量页还是复核页触发生成，均可实时查看进度与错误详情。
   - 点击顶栏 **🎨 背景** 可上传自定义页面背景图，并实时调节背景透明度与模糊度。

## 安装

环境要求：**Python 3.9+**（Windows 安装 Python 时请勾选 `Add Python to PATH`）。

- **方式一：默认自动安装（`pip`）**
  直接双击 `start.bat`（Windows）或运行 `./start.sh`（macOS / Linux）。当项目目录下不存在 `.venv` 时，启动脚本会自动通过 `python -m venv .venv` 和 `pip` 安装 `requirements.txt` 中的依赖。
- **方式二：使用 `uv` 自定义安装（推荐，速度更快）**
  提前用 `uv` 在项目根目录创建 `.venv` 并安装依赖，之后运行 `start.bat` / `./start.sh` 会直接复用该环境：
  ```bash
  uv venv .venv
  uv pip install -r requirements.txt
  ```
- **方式三：使用 `conda` 或其他虚拟环境**
  在自定义环境中安装依赖后，直接通过 `uvicorn` 启动即可：
  ```bash
  conda create -n webwuma python=3.11 -y
  conda activate webwuma
  pip install -r requirements.txt
  ```

## 快速启动

- **使用项目内置 `.venv`（默认 `pip` 或 `uv` 安装）**：
  - **Windows**：直接双击运行 `start.bat`（或在命令行执行 `start.bat`）
  - **macOS / Linux**：
    ```bash
    ./start.sh
    ```
- **使用已激活的 `conda` / 其他虚拟环境**：
  ```bash
  python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
  ```

启动后在浏览器访问 `http://127.0.0.1:8765`（使用启动脚本时会自动打开浏览器）。

首次使用请点击右上角 **⚙ 设置**，填写你的 **API 节点地址**（官方保持默认即可）、**API Token**（以及可选的 HTTP/SOCKS 代理地址，如 `http://127.0.0.1:7890`）。

## 常用快捷键

- `滚轮`：缩放画布
- `中键拖拽` 或 `Space + 拖拽`：平移画布
- `按住 Space`（复核页）：快速对比原图
- `[` / `]`：上一张 / 下一张图片
- `S`（标注页）：切换跳过此图（无码）
- `Delete` / `Backspace`（标注页）：删除当前选中框
