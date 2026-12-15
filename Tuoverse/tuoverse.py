#!/usr/bin/env python

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import shutil
import sys
from threading import Condition
import time

import curl_cffi
from bs4 import BeautifulSoup

# 修改以下三个变量即可下载其他小说。
OUTPUT_FILE = r"C:\Users\sun\Desktop\深海余烬.txt"
START_URL = "https://tuoverse.com/novel/b8232026/chapter-1.html"
CHAPTER_COUNT = 696


class RequestLimiter:
    def __init__(self, interval=1.0):
        self._condition = Condition()
        self._interval = interval
        self._next_request_at = 0.0
        self._stopped_reason = None

    def wait(self):
        with self._condition:
            while True:
                if self._stopped_reason is not None:
                    raise RuntimeError(self._stopped_reason)
                now = time.monotonic()
                delay = self._next_request_at - now
                if delay <= 0:
                    self._next_request_at = now + self._interval
                    return
                # 每次醒来重新检查截止时间，避免其他线程冷却期间仍发起新请求。
                self._condition.wait(timeout=min(delay, 1.0))

    def pause(self, seconds, slow_down=False):
        with self._condition:
            if slow_down:
                self._interval = min(self._interval * 2, 10.0)
            self._next_request_at = max(self._next_request_at, time.monotonic() + seconds)
            self._condition.notify_all()

    def stop(self, reason):
        with self._condition:
            self._stopped_reason = reason
            self._condition.notify_all()


def retry_after_seconds(retry_after, fallback):
    retry_after = (retry_after or "").strip()
    if retry_after.isascii() and retry_after.isdigit():
        return int(retry_after)
    try:
        deadline = parsedate_to_datetime(retry_after)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return fallback


def fetch_chapter(url, limiter):
    max_attempts = 5
    for attempt in range(max_attempts):
        limiter.wait()
        try:
            response = curl_cffi.get(url, impersonate="chrome", timeout=30)
        except curl_cffi.CurlError as error:
            if error.code != 35:
                raise
            if attempt == max_attempts - 1:
                raise RuntimeError(
                    f"TLS handshake failed after {max_attempts} attempts at {url}: {error}"
                ) from error
            limiter.pause(2 * 2 ** attempt)
            continue

        if response.status_code == 429:
            if attempt == max_attempts - 1:
                reason = f"HTTP 429 persisted after {max_attempts} attempts at {url}; retry later."
                limiter.stop(reason)
                raise RuntimeError(reason)
            delay = retry_after_seconds(response.headers.get("Retry-After"), 30 * 2 ** attempt)
            limiter.pause(delay, slow_down=True)
            continue

        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser", from_encoding="utf-8")
        paragraphs = soup.select("#chapterText p.novel-paragraph")
        if not paragraphs:
            raise RuntimeError(f"No chapter text found at {url}; the site may have blocked the request.")
        return "\n".join(p.get_text(strip=True) for p in paragraphs)


def download_chapter(chapter_number, url_prefix, temp_dir, limiter):
    chapter_file = temp_dir / f"{chapter_number}.txt"
    if chapter_file.exists():
        return

    url = f"{url_prefix}chapter-{chapter_number}.html"
    chapter_text = fetch_chapter(url, limiter)
    partial_file = temp_dir / f"{chapter_number}.txt.part"
    # 完整写入后才生成成功缓存，未完成的 .part 文件不会被跳过。
    partial_file.write_text(chapter_text, encoding="utf-8")
    partial_file.replace(chapter_file)


def print_progress(completed, total):
    width = 100
    filled = width * completed // total
    bar = "*" * filled + "-" * (width - filled)
    print(f"\r[{bar}] {completed}/{total}", end="", flush=True)


def merge_chapters(temp_dir, output_path):
    merged_file = temp_dir / "merged.txt.part"
    with merged_file.open("w", encoding="utf-8") as output:
        for chapter_number in range(1, CHAPTER_COUNT + 1):
            chapter_file = temp_dir / f"{chapter_number}.txt"
            with chapter_file.open("r", encoding="utf-8") as chapter:
                shutil.copyfileobj(chapter, output)
            output.write("\n\n")
    merged_file.replace(output_path)


def main():
    output_path = Path(OUTPUT_FILE).resolve()
    temp_dir = output_path.parent / ".temp"
    temp_dir.mkdir(exist_ok=True)
    url_prefix = START_URL.rsplit("chapter-", 1)[0]
    limiter = RequestLimiter()
    completed = 0
    failures = {}
    print_progress(completed, CHAPTER_COUNT)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {
            executor.submit(download_chapter, number, url_prefix, temp_dir, limiter): number
            for number in range(1, CHAPTER_COUNT + 1)
        }
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as error:
                failures[futures[future]] = str(error)
            else:
                completed += 1
            print_progress(completed, CHAPTER_COUNT)
    print()

    if failures:
        for number, error in sorted(failures.items()):
            print(f"Chapter {number} failed: {error}", file=sys.stderr)
        print(f"Download failed. Cache retained at {temp_dir}", file=sys.stderr)
        return 1

    try:
        merge_chapters(temp_dir, output_path)
    except Exception as error:
        print(f"Merge failed: {error}", file=sys.stderr)
        print(f"Cache retained at {temp_dir}", file=sys.stderr)
        return 1

    shutil.rmtree(temp_dir)
    print(f"TXT saved to {output_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
