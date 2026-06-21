"""
MinerU PDF → Markdown 转换工具包
===============================
基于 MinerU v4 精准解析 API，将 PDF 文件转换为高质量 Markdown。

用法:
    from pdf2md import MinerUClient

    client = MinerUClient(token="your_api_token")
    output_path = client.convert("input/paper.pdf", "output/")

    # 或批量转换
    results = client.convert_batch("input/", "output/")
"""

import os
import re
import json
import time
import zipfile
import tempfile
from pathlib import Path
from typing import Optional

import requests

# ============================================================
# 表格美化 CSS
# ============================================================
TABLE_CSS = """
<style>
table {
  border-collapse: collapse; margin: 12px 0; font-size: 14px;
  display: block; overflow-x: auto; max-width: 100%;
}
table th, table td {
  border: 1px solid #999; padding: 6px 10px;
  text-align: center; vertical-align: middle;
}
table th { background-color: #f0f0f0; color: #222; font-weight: bold; }
table tr:nth-child(even) { background-color: #fafafa; }
table tr:nth-child(odd)  { background-color: #fff; }
@media (prefers-color-scheme: dark) {
  table th, table td { border-color: #555; }
  table th { background-color: #333; color: #eee; }
  table tr:nth-child(even) { background-color: #1e1e1e; }
  table tr:nth-child(odd)  { background-color: #252525; }
  table tr:hover { background-color: #3a3a3a; }
}
</style>
"""


# ============================================================
# HTML 表格 → Markdown 转换
# ============================================================
def _html_table_to_markdown(html: str) -> Optional[str]:
    """将简单 HTML 表格转为 Markdown 管道表格。合并单元格表格返回 None。"""
    if re.search(r'(colspan|rowspan)\s*=', html, re.IGNORECASE):
        return None

    rows = re.findall(r'<tr>(.*?)</tr>', html, re.DOTALL | re.IGNORECASE)
    if len(rows) < 2:
        return None

    parsed_rows = []
    col_count = 0
    for row_html in rows:
        cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row_html, re.DOTALL | re.IGNORECASE)
        cleaned = []
        for c in cells:
            text = re.sub(r'<[^>]+>', '', c).strip()
            text = text.replace('|', '&#124;')
            cleaned.append(text)
        if cleaned:
            parsed_rows.append(cleaned)
            col_count = max(col_count, len(cleaned))

    if col_count < 2 or len(parsed_rows) < 2:
        return None

    for row in parsed_rows:
        while len(row) < col_count:
            row.append('')

    lines = [
        '| ' + ' | '.join(parsed_rows[0]) + ' |',
        '| ' + ' | '.join(['---'] * col_count) + ' |',
    ]
    for row in parsed_rows[1:]:
        lines.append('| ' + ' | '.join(row) + ' |')
    return '\n'.join(lines)


def _format_html_table(html: str) -> str:
    """格式化 HTML 表格：添加缩进和 border 属性。"""
    if 'border=' not in html[:100]:
        html = html.replace('<table>', '<table border="1">', 1)
        html = re.sub(r'<table\s+', '<table border="1" ', html, count=1)
    html = re.sub(r'</tr>', '</tr>\n', html)
    html = re.sub(r'(<tr[^>]*>)', r'  \1', html)
    html = re.sub(r'(<t[dh][^>]*>)', r'    \1', html)
    return html


def _get_table_image_map(json_path: Path) -> dict:
    """从 content_list_v2.json 提取 表格HTML→图片路径 映射。"""
    if not json_path.exists():
        return {}
    data = json.loads(json_path.read_text(encoding="utf-8"))
    mapping = {}
    for page in data:
        for item in page:
            if isinstance(item, dict) and item.get("type") == "table":
                html = item.get("content", {}).get("html", "")
                img = item.get("content", {}).get("image_source", {}).get("path", "")
                if html and img:
                    key = re.sub(r'\s+', '', html)[:80]
                    mapping[key] = img
    return mapping


def _postprocess_markdown(md_content: str, table_image_map: dict = None) -> str:
    """后处理 Markdown：美化表格 + 附加表格截图 + CSS 注入。"""
    if table_image_map is None:
        table_image_map = {}

    def replace_table(match):
        html = match.group(0)
        key = re.sub(r'\s+', '', html)[:80]
        img_path = table_image_map.get(key, '')

        md_table = _html_table_to_markdown(html)
        if md_table:
            result = md_table
            if img_path:
                result += f'\n\n> 表格截图：\n\n![]({img_path})\n'
            return result
        else:
            formatted = _format_html_table(html)
            if img_path:
                formatted += f'\n\n> 表格截图（高清原图）：\n\n![]({img_path})\n'
            return formatted

    md_content = re.sub(r'<table>.*?</table>', replace_table,
                        md_content, flags=re.DOTALL | re.IGNORECASE)

    if '<table' in md_content:
        first_heading = re.search(r'^# ', md_content, re.MULTILINE)
        if first_heading:
            pos = first_heading.start()
            md_content = md_content[:pos] + TABLE_CSS + '\n' + md_content[pos:]
        else:
            md_content = TABLE_CSS + '\n' + md_content

    return md_content


# ============================================================
# MinerU 客户端
# ============================================================
class MinerUClient:
    """MinerU v4 API 客户端。"""

    BASE_URL = "https://mineru.net"

    def __init__(
        self,
        token: str,
        model: str = "pipeline",
        language: str = "ch",
        enable_formula: bool = True,
        enable_table: bool = True,
        is_ocr: bool = False,
        poll_interval: int = 5,
        poll_timeout: int = 1200,
        request_timeout: int = 30,
        on_progress: callable = None,
    ):
        """
        参数:
            token:           MinerU API Token（在 https://mineru.net/apiManage 创建）
            model:           模型版本: "pipeline" (快速) / "vlm" / "MinerU-HTML"
            language:        文档语言，默认 "ch"
            enable_formula:  是否开启公式识别
            enable_table:    是否开启表格识别
            is_ocr:          是否启用 OCR
            poll_interval:   轮询间隔（秒）
            poll_timeout:    轮询超时（秒）
            request_timeout: 单次 HTTP 请求超时（秒）
            on_progress:     进度回调函数: fn(stage, message)
        """
        self.token = token
        self.model = model
        self.language = language
        self.enable_formula = enable_formula
        self.enable_table = enable_table
        self.is_ocr = is_ocr
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.request_timeout = request_timeout
        self.on_progress = on_progress

    def _log(self, stage: str, message: str):
        """输出进度信息。"""
        if self.on_progress:
            self.on_progress(stage, message)

    # ---- HTTP 请求 ----
    def _request(self, method: str, url: str, *,
                 json_data: dict = None, data: bytes = None,
                 timeout: int = None, max_retries: int = 5) -> Optional[requests.Response]:
        """发送 HTTP 请求，自动重试。"""
        if timeout is None:
            timeout = self.request_timeout
        headers = {"Authorization": f"Bearer {self.token}"}
        if json_data:
            headers["Content-Type"] = "application/json"

        for attempt in range(max_retries):
            try:
                if method == "GET":
                    return requests.get(url, headers=headers, timeout=timeout)
                elif method == "POST":
                    return requests.post(url, headers=headers, json=json_data, timeout=timeout)
                elif method == "PUT":
                    return requests.put(url, data=data, timeout=120)
            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout,
                    requests.exceptions.RequestException) as e:
                if attempt < max_retries - 1:
                    time.sleep((attempt + 1) * 2)
                else:
                    raise e
        return None

    def _check(self, resp: Optional[requests.Response], label: str) -> Optional[dict]:
        """检查 API 响应，成功返回解析后 JSON，失败返回 None。"""
        if resp is None:
            return None
        try:
            result = resp.json()
        except Exception:
            raise RuntimeError(f"{label}: 响应非 JSON (HTTP {resp.status_code}): {resp.text[:200]}")
        code = result.get("code")
        if code != 0:
            raise RuntimeError(f"{label}: code={code}, msg={result.get('msg')}, "
                               f"trace_id={result.get('trace_id', 'N/A')}")
        return result

    # ---- 上传 ----
    def _upload(self, file_path: Path) -> str:
        """上传单个 PDF 文件，返回 batch_id。"""
        file_name = file_path.name
        file_bytes = file_path.read_bytes()

        # 申请上传链接
        payload = {
            "files": [{"name": file_name}],
            "model_version": self.model,
            "enable_formula": self.enable_formula,
            "enable_table": self.enable_table,
            "language": self.language,
        }
        self._log("upload", f"申请上传链接...")
        resp = self._request("POST", f"{self.BASE_URL}/api/v4/file-urls/batch", json_data=payload)
        result = self._check(resp, "申请上传链接")
        batch_id = result["data"]["batch_id"]
        urls = result["data"]["file_urls"]
        self._log("upload", f"batch_id={batch_id}")
        if not urls:
            raise RuntimeError("未获取到上传链接")

        # PUT 上传
        self._log("upload", f"上传文件中 ({len(file_bytes)/1024/1024:.1f} MB)...")
        for attempt in range(3):
            resp = self._request("PUT", urls[0], data=file_bytes)
            if resp and resp.status_code in (200, 201):
                self._log("upload", "上传成功")
                return batch_id
            if attempt < 2:
                time.sleep(2)
        raise RuntimeError("文件上传失败")

    # ---- 轮询 ----
    def _poll(self, batch_id: str) -> list[dict]:
        """轮询批量任务直到全部完成。"""
        url = f"{self.BASE_URL}/api/v4/extract-results/batch/{batch_id}"
        start = time.time()
        self._log("poll", "等待解析...")

        while time.time() - start < self.poll_timeout:
            resp = self._request("GET", url)
            result = self._check(resp, "查询任务")
            if not result:
                elapsed = int(time.time() - start)
                if elapsed > 0:
                    self._log("poll", f"等待解析... ({elapsed}s)")
                time.sleep(self.poll_interval)
                continue

            items = result["data"].get("extract_result", [])
            if not items:
                time.sleep(self.poll_interval)
                continue

            all_done = True
            for item in items:
                state = item.get("state")
                if state == "failed":
                    raise RuntimeError(f"解析失败: {item.get('err_msg', '未知错误')}")
                if state != "done":
                    all_done = False

            if all_done:
                elapsed = int(time.time() - start)
                self._log("poll", f"解析完成 ({elapsed}s)")
                return items
            time.sleep(self.poll_interval)

        raise TimeoutError(f"轮询超时 ({self.poll_timeout}s)，batch_id={batch_id}")

    # ---- 下载 & 提取 ----
    def _download_and_extract(self, extract_results: list[dict], output_dir: Path) -> list[Path]:
        """下载 ZIP → 解压全部内容 → 后处理 Markdown。返回输出文件路径列表。"""
        output_dir.mkdir(parents=True, exist_ok=True)
        output_paths = []

        for item in extract_results:
            name = item.get("file_name", "unknown")
            state = item.get("state")
            zip_url = item.get("full_zip_url", "")

            if state != "done" or not zip_url:
                continue

            # 下载 ZIP
            self._log("download", f"下载 {name} 的结果...")
            resp = None
            for attempt in range(3):
                resp = self._request("GET", zip_url)
                if resp and resp.status_code == 200:
                    break
                if attempt < 2:
                    time.sleep(2)
            if not resp or resp.status_code != 200:
                raise RuntimeError(f"下载 {name} 结果失败")

            # 解压
            stem = Path(name).stem
            out_dir = output_dir / stem
            out_dir.mkdir(parents=True, exist_ok=True)

            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
                tmp.write(resp.content)
                tmp_path = Path(tmp.name)

            md_raw = None
            json_path = None
            img_count = 0

            with zipfile.ZipFile(tmp_path, "r") as zf:
                for member in zf.namelist():
                    if member.endswith("_origin.pdf") or member.endswith("layout.json") or member.endswith("_model.json"):
                        continue

                    target = out_dir / member
                    if member.endswith("/"):
                        target.mkdir(parents=True, exist_ok=True)
                        continue

                    target.parent.mkdir(parents=True, exist_ok=True)
                    content = zf.read(member)

                    if member == "full.md" or member.endswith("_full.md"):
                        md_raw = content.decode("utf-8")
                    elif member.startswith("images/"):
                        target.write_bytes(content)
                        img_count += 1
                    elif member.endswith("_content_list_v2.json"):
                        target.write_bytes(content)
                        json_path = target
                    else:
                        target.write_bytes(content)

            # 后处理 Markdown
            if md_raw:
                table_image_map = _get_table_image_map(json_path) if json_path else {}
                processed = _postprocess_markdown(md_raw, table_image_map)
                md_target = out_dir / f"{stem}.md"
                md_target.write_text(processed, encoding="utf-8")
                output_paths.append(md_target)

            tmp_path.unlink()

        return output_paths

    # ---- 公开 API ----
    def convert(self, input_path: str | Path, output_dir: str | Path = "output") -> Path:
        """
        转换单个 PDF 文件为 Markdown。

        参数:
            input_path:  PDF 文件路径
            output_dir:  输出目录（默认 "output"）

        返回:
            生成的 .md 文件路径

        示例:
            client.convert("paper.pdf", "output/")
        """
        input_path = Path(input_path)
        if not input_path.exists():
            raise FileNotFoundError(f"文件不存在: {input_path}")
        if input_path.suffix.lower() != ".pdf":
            raise ValueError(f"仅支持 PDF 文件，不支持: {input_path.suffix}")

        output_dir = Path(output_dir)
        stem = input_path.stem
        expected_md = output_dir / stem / f"{stem}.md"
        if expected_md.exists():
            self._log("upload", f"⏭️ 跳过已存在: {expected_md}")
            return expected_md

        batch_id = self._upload(input_path)
        results = self._poll(batch_id)
        paths = self._download_and_extract(results, output_dir)
        return paths[0] if paths else None

    def convert_batch(self, input_dir: str | Path, output_dir: str | Path = "output") -> list[Path]:
        """
        批量转换目录下所有 PDF 文件。

        参数:
            input_dir:   包含 PDF 文件的目录
            output_dir:  输出目录（默认 "output"）

        返回:
            生成的 .md 文件路径列表

        示例:
            client.convert_batch("papers/", "results/")
        """
        input_dir = Path(input_dir)
        pdf_files = sorted(input_dir.glob("*.pdf"))
        if not pdf_files:
            raise FileNotFoundError(f"{input_dir}/ 下没有 PDF 文件")

        output_paths = []
        for pdf in pdf_files:
            path = self.convert(pdf, output_dir)
            if path:
                output_paths.append(path)
        return output_paths

    @classmethod
    def from_env(cls, **kwargs) -> "MinerUClient":
        """
        从 .env 文件创建客户端。读取 MINERU_TOKEN 环境变量。

        示例:
            client = MinerUClient.from_env()
        """
        from dotenv import load_dotenv
        env_path = Path(__file__).resolve().parent.parent / ".env"
        load_dotenv(env_path)
        token = os.environ.get("MINERU_TOKEN", "")
        if not token:
            raise ValueError("MINERU_TOKEN 未在 .env 中配置")
        return cls(token=token, **kwargs)
