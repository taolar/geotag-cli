"""Batch photographs across independent ExifTool processes, without re-encoding."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import heapq
import math
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET

from tqdm import tqdm


EXTENSIONS = frozenset("jpg jpeg jpe heic heif hif avif tif tiff arw sr2 srf cr2 cr3 crw nef nrw orf rw2 raf dng pef srw rwl raw 3fr fff iiq mos kdc dcr mef erf".split())
PROGRESS = re.compile(r"^======== .* \[(\d+)/(\d+)\]$")
SUMMARY = re.compile(r"^\s*(\d+) (image files updated|image files unchanged|files weren't updated due to errors|files could not be read)$")
NETWORK_FS = frozenset({"smbfs", "cifs", "nfs", "nfs4", "afpfs", "webdav"})


@dataclass(frozen=True)
class Photo:
    path: Path
    size: int


@dataclass
class Result:
    updated: int = 0
    unchanged: int = 0
    failed: int = 0
    warnings: int = 0
    errors: int = 0
    returncode: int = 0


def check_gpx(path):
    """Fail before opening any photos if the GPX contains no usable timed point."""
    if not path.is_file():
        raise ValueError(f"GPX 文件不存在：{path}")
    count = 0
    root_checked = False
    try:
        for event, element in ET.iterparse(path, events=("start", "end")):
            tag = element.tag.rsplit("}", 1)[-1]
            if not root_checked:
                if tag != "gpx":
                    raise ValueError("轨迹文件不是 GPX 格式。")
                root_checked = True
            if event != "end" or tag not in {"trkpt", "rtept", "wpt"}:
                continue
            stamp = next((child.text for child in element if child.tag.rsplit("}", 1)[-1] == "time"), None)
            try:
                lat, lon = float(element.attrib["lat"]), float(element.attrib["lon"])
                moment = datetime.fromisoformat((stamp or "").strip().replace("Z", "+00:00"))
                if (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90
                        and -180 <= lon <= 180 and moment.tzinfo is not None):
                    count += 1
            except (ValueError, KeyError):
                pass
            element.clear()
    except ET.ParseError as exc:
        raise ValueError(f"GPX 文件损坏：{exc}") from exc
    if not count:
        raise ValueError("GPX 中没有同时包含坐标和带时区时间的有效轨迹点。")
    return count


def scan_photos(folder):
    photos = []
    seen = set()
    if not folder.is_dir():
        raise ValueError(f"照片文件夹不存在：{folder}")

    def onerror(error):
        raise error

    for directory, dirs, names in os.walk(folder, followlinks=False, onerror=onerror):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or Path(name).suffix.lower().lstrip(".") not in EXTENSIONS:
                continue
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            if "\n" in str(path) or "\r" in str(path):
                raise ValueError(f"文件名含换行，请先重命名：{str(path)!r}")
            info = path.stat()
            identity = (info.st_dev, info.st_ino)
            if identity in seen:
                raise ValueError(f"检测到照片的硬链接，避免重复或遗漏写入，请先移出重复链接：{path}")
            seen.add(identity)
            photos.append(Photo(path, info.st_size))
    return photos


def filesystem_type(folder):
    """Identify macOS network mounts without assuming every /Volumes disk is NAS."""
    if sys.platform != "darwin":
        return "unknown"
    try:
        output = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    matches = []
    for line in output.splitlines():
        match = re.search(r" on (.*) \(([^, )]+)", line)
        if match:
            mount, kind = match.groups()
            if str(folder) == mount or str(folder).startswith(mount.rstrip("/") + "/"):
                matches.append((len(mount), kind))
    return max(matches)[1] if matches else "unknown"


def split_work(photos, jobs):
    """Balance bytes, so one worker does not get all large RAW files."""
    buckets = [[] for _ in range(jobs)]
    loads = [(0, index) for index in range(jobs)]
    heapq.heapify(loads)
    for photo in sorted(photos, key=lambda item: item.size, reverse=True):
        size, index = heapq.heappop(loads)
        buckets[index].append(photo)
        heapq.heappush(loads, (size + max(photo.size, 1), index))
    return buckets


def process_batch(index, photos, args, exiftool, workdir, events, stop, processes, lock):
    result = Result()
    completed = 0
    argfile = workdir / f"worker-{index}.args"
    argfile.write_text("\n".join(str(photo.path) for photo in photos) + "\n", encoding="utf-8")
    command = [exiftool, "-charset", "filename=UTF8", "-P", "-progress"]
    if not args.backup:
        command.append("-overwrite_original")
    if args.geosync is not None:
        command.append(f"-geosync={args.geosync}")
    command.extend(["-geotag", str(args.gpx)])
    if args.timezone:
        # Explicitly override the camera's recorded time zone when requested.
        command.append("-geotime<${DateTimeOriginal}" + args.timezone)
    command.extend(["-@", str(argfile)])
    proc = None
    try:
        with lock:
            if stop.is_set():
                return Result(returncode=130)
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                                    start_new_session=True)
            processes[index] = proc
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            events.put(("log", index, line))
            match = PROGRESS.match(line)
            if match:
                # ExifTool announces a file BEFORE writing it. Only its predecessor
                # is finished; the final file is counted after the summary/exit.
                done = min(int(match.group(1)) - 1, len(photos))
                if done > completed:
                    events.put(("progress", index, done - completed))
                    completed = done
            match = SUMMARY.match(line)
            if match:
                number, kind = int(match.group(1)), match.group(2)
                if kind == "image files updated":
                    result.updated += number
                elif kind == "image files unchanged":
                    result.unchanged += number
                else:
                    result.failed += number
            if line.startswith("Warning:"):
                result.warnings += 1
                events.put(("notice", index, line))
            elif line.startswith("Error:"):
                result.errors += 1
                events.put(("notice", index, line))
        result.returncode = proc.wait()
        accounted = result.updated + result.unchanged + result.failed
        if accounted > completed:
            events.put(("progress", index, min(accounted, len(photos)) - completed))
        if accounted != len(photos) and not stop.is_set():
            result.failed += max(0, len(photos) - accounted)
            result.returncode = result.returncode or 1
            events.put(("notice", index, f"进程 {index} 的结果不完整：应处理 {len(photos)}，已汇报 {accounted}。"))
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            proc.stdout.close()
        with lock:
            processes.pop(index, None)
    return result


def run_batches(photos, jobs, args, exiftool, log_path):
    events = queue.Queue()
    stop = threading.Event()
    processes = {}
    lock = threading.Lock()
    notices = 0
    interrupted = False
    results = []
    with tempfile.TemporaryDirectory(prefix="geotag-") as temporary, log_path.open("x", encoding="utf-8") as log:
        log.write(f"GPX: {args.gpx}\n照片目录: {args.folder}\n照片数: {len(photos)}; 进程数: {jobs}\n")
        with ThreadPoolExecutor(max_workers=jobs) as readers, tqdm(total=len(photos), desc="GPS 打标", unit="张", dynamic_ncols=True) as progress:
            # Threads only drain pipes. The actual work runs in independent Perl
            # processes, one ExifTool process/GPX load per bucket, with no GIL limit.
            futures = {readers.submit(process_batch, index, batch, args, exiftool, Path(temporary),
                                      events, stop, processes, lock): len(batch)
                       for index, batch in enumerate(split_work(photos, jobs), 1)}
            while True:
                try:
                    if all(future.done() for future in futures) and events.empty():
                        break
                    try:
                        kind, index, value = events.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if kind == "progress":
                        progress.update(min(value, len(photos) - progress.n))
                    elif kind == "log":
                        log.write(f"[{index}] {value}\n")
                    else:
                        log.write(f"[提示] {value}\n")
                        if notices < 5:
                            tqdm.write(value, file=sys.stderr)
                        notices += 1
                except KeyboardInterrupt:
                    interrupted = True
                    stop.set()
                    tqdm.write("正在停止：等待 ExifTool 结束当前文件；已写入的 GPS 会保留。", file=sys.stderr)
                    with lock:
                        for proc in processes.values():
                            if proc.poll() is None:
                                try:
                                    proc.send_signal(signal.SIGINT)
                                except ProcessLookupError:
                                    pass
            for future, batch_size in futures.items():
                try:
                    results.append(future.result())
                except Exception as exc:
                    log.write(f"进程异常：{exc}\n")
                    tqdm.write(f"进程异常：{exc}", file=sys.stderr)
                    results.append(Result(returncode=1, errors=1, failed=batch_size))
        if notices > 5:
            print(f"其余 {notices - 5} 条提示请查看日志。")
    return results, interrupted


def positive_jobs(value):
    number = int(value)
    if not 1 <= number <= 64:
        raise argparse.ArgumentTypeError("进程数必须在 1～64 之间。")
    return number


def timezone_offset(value):
    if not re.fullmatch(r"[+-](?:0\d|1[0-4]):[0-5]\d", value) or (value[1:3] == "14" and value[4:] != "00"):
        raise argparse.ArgumentTypeError("时区格式例如 +08:00 或 -05:00。")
    return value


def parser():
    command = argparse.ArgumentParser(
        description="用多个 ExifTool 进程递归给照片写入 GPX 坐标，并显示 tqdm 进度条。",
        epilog="默认直接更新照片、不另存原件，保留文件修改时间（等同原命令 -overwrite_original -P）。")
    command.add_argument("gpx", type=Path, help="GPX 轨迹文件")
    command.add_argument("folder", type=Path, help="照片文件夹，自动包含子文件夹")
    command.add_argument("-j", "--jobs", type=positive_jobs, help="进程数；默认本地小照片最多 16 个、大文件最多 8 个，NAS 最多 2 个")
    command.add_argument("--dry-run", action="store_true", help="仅检查 GPX、统计照片，不写入 GPS")
    command.add_argument("--backup", action="store_true", help="保留 ExifTool 的 *_original 备份")
    command.add_argument("--timezone", type=timezone_offset, help="覆盖相机时间的时区，例如 +08:00（通常无需设置）")
    command.add_argument("--geosync", help="相机时间校正，例如 +60 表示相机慢了 60 秒")
    command.add_argument("--version", action="version", version="geotag 1.1.0")
    return command


def main(argv=None):
    args = parser().parse_args(argv)
    started = time.perf_counter()
    try:
        args.gpx = args.gpx.expanduser().resolve(strict=True)
        args.folder = args.folder.expanduser().resolve(strict=True)
        points = check_gpx(args.gpx)
        print("正在扫描照片…", flush=True)
        photos = scan_photos(args.folder)
        if not photos:
            print("没有找到支持的照片。支持 JPG、HEIC、TIFF 及常见 RAW 格式。", file=sys.stderr)
            return 2
        kind = filesystem_type(args.folder)
        is_network = kind in NETWORK_FS
        total_bytes = sum(photo.size for photo in photos)
        # M3 Max measurements favor more workers for small JPEGs, but fewer
        # concurrent rewrites for large RAWs. This is a coarse I/O heuristic;
        # --jobs remains available for a particular drive or workload.
        local_limit = 8 if total_bytes >= len(photos) * 32 * 1024 ** 2 else 16
        jobs = min(args.jobs or min(os.cpu_count() or 1, 2 if is_network else local_limit), len(photos))
        size_gib = total_bytes / 1024 ** 3
        print(f"找到 {len(photos)} 张照片（{size_gib:.2f} GiB），{points} 个轨迹点；使用 {jobs} 个进程。", flush=True)
        if is_network:
            print("检测到 NAS / 网络盘，默认限制并发；可用 -j 调整。", flush=True)
        if args.dry_run:
            print("预览完成，没有修改照片；尚未逐张检查拍摄时间是否匹配轨迹。")
            return 0
        exiftool = shutil.which("exiftool")
        if exiftool is None:
            raise ValueError("未找到 ExifTool。macOS 可先运行：brew install exiftool")
        logdir = Path.home() / ("Library/Logs/geotag" if sys.platform == "darwin" else ".local/state/geotag")
        logdir.mkdir(parents=True, exist_ok=True)
        log_path = logdir / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8] + ".log")
        print(f"日志：{log_path}", flush=True)
        results, interrupted = run_batches(photos, jobs, args, exiftool, log_path)
        elapsed = time.perf_counter() - started
        totals = {name: sum(getattr(result, name) for result in results)
                  for name in ("updated", "unchanged", "failed", "warnings", "errors")}
        print(f"{'已中断' if interrupted else '处理结束'}：更新 {totals['updated']} 张，未改动 {totals['unchanged']} 张，"
              f"失败 {totals['failed']} 张；警告 {totals['warnings']} 条。耗时 {elapsed:.2f} 秒。")
        if totals["unchanged"]:
            print("未改动可能是 GPS 已相同，也可能是时间未匹配；请结合警告和日志判断。")
        if interrupted:
            return 130
        return 1 if any(result.returncode or result.failed or result.errors or result.warnings for result in results) else 0
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
