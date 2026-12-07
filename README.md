# 📍 geotag-cli (`photo-geotag-cli`)

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/Engine-Parallel%20ExifTool-10B981?style=flat-square" alt="Parallel ExifTool" />
  <img src="https://img.shields.io/badge/Formats-RAW%20%7C%20HEIC%20%7C%20JPEG%20%7C%20DNG-F59E0B?style=flat-square" alt="RAW/HEIC/JPEG" />
  <img src="https://img.shields.io/badge/Version-v1.1.0-10B981?style=flat-square" alt="Version" />
  <img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="MIT License" />
</p>

> **High-throughput multi-process ExifTool GPX photo geotagging CLI with real-time `tqdm` progress bar** — lossless EXIF GPS writing (zero re-encoding), size-balanced worker sharding, pre-flight GPX validation, and SMB/NAS-safe mode.
>
> **geotag-cli** 是一款专为大批量摄影原片（ARW / CR3 / NEF / RAF / DNG / HEIC / JPEG）打造的多进程并行 `ExifTool` 轨迹打标命令行工具：彻底告别单进程黑盒等待，带实时 `tqdm` 进度条与吞吐统计，安全无损写入 GPS 坐标。

---

## ✨ Highlights / 核心亮点

- **Multi-Process Persistent ExifTool Workers**：按文件大小均衡分片（LPT 贪心装箱），多路独立 `ExifTool` 进程并行写入，充分压榨多核 CPU 与 SSD 并发 I/O。
- **Zero Re-Encoding（100% 无损元数据写入）**：只更新 GPS 坐标标签，不重新解码/压缩像素；支持 `-geosync` 相机时差微调与 `--no-backup` / 默认安全策略。
- **Pre-Flight GPX Validation**：在触碰任何一张照片前，毫秒级流式解析 `.gpx` 文件，提前拦截损坏轨迹或缺失带时区时间戳的无效轨迹点。
- **Real-Time Progress & Network-FS Awareness**：内置 `tqdm` 实时进度、速率与汇总报表；自动识别 SMB/NFS/WebDAV 网络挂载盘并给出稳妥并发策略，避免网络锁冲突。

## 🏗️ Workflow / 并行分片流程

```mermaid
flowchart LR
    GPX["GPX Track\n(.gpx)"] --> VAL["Pre-Flight GPX\nValidator"]
    DIR["Photo Folder\n(RAW / HEIC / JPG)"] --> SCAN["Recursive Scanner\n& Size-Balanced Sharding"]
    VAL --> POOL["Multi-Process\nExifTool Worker Pool"]
    SCAN --> POOL
    POOL --> BAR["Live tqdm Progress Bar\n& Updated/Unchanged Summary"]
```

## 🚀 Quick Start / 安装与使用

### Prerequisites / 依赖
- Python 3.9+
- [`exiftool`](https://exiftool.org/)（macOS 可通过 `brew install exiftool` 安装）

### Install / 安装
```bash
git clone https://github.com/taolar/geotag-cli.git
cd geotag-cli
chmod +x install.sh
./install.sh
```

### Usage / 常用命令
```bash
# 给本地照片目录并行写入 GPX 轨迹坐标
geotag "track.gpx" "/path/to/photos"

# 针对 SMB/NAS 网络盘手动限制并发数为 2
geotag "track.gpx" "/Volumes/NAS/TripPhotos" -j 2

# 运行单元测试
python3 -m unittest discover -s tests
```

## 📊 Benchmark / 实测参考

仓库附带 `benchmark-results.json` 与 `benchmark-m3max-20261115.json`，记录了在 Apple Silicon (M3 Max) 上多进程并发相比传统单进程 `exiftool -geotag` 的真实加速比。

---

<p align="center">
  如果 geotag-cli 帮你更快点亮了全球摄影足迹地图，欢迎点一颗 ⭐ <b>Star</b>！<br/>
  If geotag-cli speeds up your photo geotagging workflow, please leave a ⭐ <b>Star</b>!
</p>
