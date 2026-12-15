"""确定性 HTML/SVG 逐帧渲染、静帧直出与 DOM 硬检（显式 I/O，可选依赖 playwright + ffmpeg）。"""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
import os
import pathlib
import subprocess
import sys
import tempfile
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from libs.core.errors import (
    BudgetExceededError,
    ContractViolationError,
    InputInvalidError,
    SourceUnavailableError,
)
from libs.media_kit import build_video_encode_args
from libs.motion_kit._legacy import _atomic_tmp_path, _require_bin, _validate_even_size


def _discover_chromium_executable() -> pathlib.Path | None:
    roots: list[pathlib.Path] = [
        pathlib.Path.home() / "Library" / "Caches" / "ms-playwright",
        pathlib.Path.home() / ".cache" / "ms-playwright",
    ]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        roots.append(pathlib.Path(local_app_data) / "ms-playwright")
    patterns = (
        "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
        "chromium_headless_shell-*/chrome-win/headless_shell.exe",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        "chromium-*/chrome-linux/chrome",
        "chromium-*/chrome-win/chrome.exe",
    )
    for root in roots:
        if not root.exists():
            continue
        for pat in patterns:
            for candidate in sorted(root.glob(pat), reverse=True):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate
    return None


def _build_webgl_args(
    webgl: bool,
    webgl_backend: Literal["auto", "swiftshader", "hardware"],
) -> list[str]:
    if not webgl:
        return []
    if webgl_backend not in {"auto", "swiftshader", "hardware"}:
        raise InputInvalidError(
            f"Unsupported webgl_backend {webgl_backend!r}; expected 'auto', 'swiftshader', or 'hardware'"
        )
    if webgl_backend == "swiftshader":
        return ["--enable-webgl", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader"]
    if webgl_backend == "hardware":
        if sys.platform == "win32":
            # Headless Chromium on Windows falls back to SwiftShader unless ANGLE/D3D11 is forced.
            return [
                "--enable-webgl",
                "--enable-gpu",
                "--ignore-gpu-blocklist",
                "--use-angle=d3d11",
                "--enable-gpu-rasterization",
            ]
        return ["--enable-webgl", "--ignore-gpu-blocklist"]
    # auto: prefer hardware on macOS, allow swiftshader fallback on headless Linux
    if sys.platform == "darwin":
        return ["--enable-webgl", "--ignore-gpu-blocklist"]
    return ["--enable-webgl", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader"]


def _launch_chromium(
    pw: Any,
    *,
    launch_args: Sequence[str] = (),
    browser_executable_path: str | pathlib.Path | None = None,
) -> Any:
    kwargs: dict[str, Any] = {"headless": True}
    if launch_args:
        kwargs["args"] = list(launch_args)
    if browser_executable_path is not None:
        kwargs["executable_path"] = str(browser_executable_path)
        return pw.chromium.launch(**kwargs)

    try:
        return pw.chromium.launch(**kwargs)
    except Exception:
        discovered = _discover_chromium_executable()
        if discovered is None:
            raise
        kwargs["executable_path"] = str(discovered)
        return pw.chromium.launch(**kwargs)


def _file_url_to_path(url: str) -> pathlib.Path:
    """Convert a file:// URL to a resolved local path (handles Windows drive letters and UNC hosts)."""
    parsed = urlparse(url)
    raw_path = unquote(parsed.path)
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        raw_path = f"//{parsed.netloc}{raw_path}"
    elif sys.platform == "win32" and len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
        # file:///C:/foo -> urlparse().path == "/C:/foo"; strip the leading slash for WindowsPath.
        raw_path = raw_path[1:]
    return pathlib.Path(raw_path).resolve()


def _install_sandbox_route(
    page: Any,
    *,
    allowed_local_roots: Sequence[str | pathlib.Path] = (),
) -> None:
    resolved_roots = [pathlib.Path(r).resolve() for r in allowed_local_roots]

    def _route_handler(route: Any) -> None:
        url: str = route.request.url
        if url.startswith("data:") or url == "about:blank":
            route.continue_()
            return
        if url.startswith("file://") and resolved_roots:
            target = _file_url_to_path(url)
            for root in resolved_roots:
                try:
                    target.relative_to(root)
                    route.continue_()
                    return
                except ValueError:
                    continue
        route.abort("blockedbyclient")

    page.route("**/*", _route_handler)


def _resolve_html_source(html_source: str | pathlib.Path) -> tuple[str | None, str | None, list[pathlib.Path]]:
    is_file = isinstance(html_source, pathlib.Path) or (
        isinstance(html_source, str) and "<" not in html_source and pathlib.Path(html_source).exists()
    )
    if is_file:
        html_path = pathlib.Path(html_source).resolve()
        if not html_path.exists():
            raise InputInvalidError(f"html_source file not found: {html_path}")
        return html_path.as_uri(), None, [html_path.parent]
    if not isinstance(html_source, str) or not html_source.strip():
        raise InputInvalidError("html_source must be an existing file path or non-empty HTML string")
    return None, html_source, []


def _load_page(page: Any, page_url: str | None, raw_html: str | None, *, timeout_ms: int) -> None:
    if page_url is not None:
        page.goto(page_url, wait_until="load", timeout=timeout_ms)
    else:
        assert raw_html is not None
        page.set_content(raw_html, wait_until="load", timeout=timeout_ms)
    page.evaluate("async () => { if (document.fonts && document.fonts.ready) { await document.fonts.ready; } }")


def _seek_frame(page: Any, frame_idx: int, fps: int, props: dict[str, Any]) -> None:
    page.evaluate(
        """async ([f, fpsVal, p]) => {
            if (typeof window.seekFrame === 'function') {
                await window.seekFrame(f, fpsVal, p);
            }
        }""",
        [int(frame_idx), int(fps), props],
    )


def render_html_still(
    html_source: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    frame: int = 0,
    width: int = 1280,
    height: int = 720,
    fps: int = 30,
    props: dict[str, Any] | None = None,
    transparent: bool = False,
    webgl: bool = False,
    webgl_backend: Literal["auto", "swiftshader", "hardware"] = "auto",
    block_external_requests: bool = True,
    allowed_local_roots: Sequence[str | pathlib.Path] = (),
    browser_executable_path: str | pathlib.Path | None = None,
    timeout_seconds: float = 60.0,
) -> pathlib.Path:
    """将 HTML/SVG 场景的指定单帧确定性渲染为 PNG 静帧（原子落盘，不启动 FFmpeg）。

    适用于 Layer 1 版式静帧预演与封面直出。依赖可选包 ``playwright``。
    """
    if width <= 0 or height <= 0 or fps <= 0 or frame < 0:
        raise InputInvalidError("width, height, fps must be positive and frame >= 0")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SourceUnavailableError(
            "playwright is required for render_html_still(); install playwright and chromium"
        ) from exc

    page_url, raw_html, implicit_roots = _resolve_html_source(html_source)
    out = pathlib.Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = _atomic_tmp_path(out, suffix=".png")
    props_payload = props or {}
    timeout_ms = int(timeout_seconds * 1000)
    launch_args = _build_webgl_args(webgl, webgl_backend)

    try:
        with sync_playwright() as pw:
            browser = _launch_chromium(
                pw,
                launch_args=launch_args,
                browser_executable_path=browser_executable_path,
            )
            try:
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=1,
                )
                page = context.new_page()
                if block_external_requests:
                    _install_sandbox_route(page, allowed_local_roots=[*implicit_roots, *allowed_local_roots])
                _load_page(page, page_url, raw_html, timeout_ms=timeout_ms)
                _seek_frame(page, frame, fps, props_payload)
                page.screenshot(path=str(tmp), type="png", omit_background=transparent, full_page=False)
            finally:
                browser.close()
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def audit_html_frames(
    html_source: str | pathlib.Path,
    *,
    frames: Sequence[int],
    width: int = 1280,
    height: int = 720,
    fps: int = 30,
    props: dict[str, Any] | None = None,
    safe_zone: dict[str, float] | None = None,
    block_external_requests: bool = True,
    allowed_local_roots: Sequence[str | pathlib.Path] = (),
    browser_executable_path: str | pathlib.Path | None = None,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """在指定关键帧上对 HTML/SVG 场景执行 DOM 溢出、安全区越界与字体加载硬检。

    独立于 ``render_html_frames()`` 以保持后者返回 ``pathlib.Path`` 的向后兼容签名。
    """
    if not frames:
        raise InputInvalidError("frames must be a non-empty sequence")
    if width <= 0 or height <= 0 or fps <= 0:
        raise InputInvalidError("width, height, fps must be positive integers")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SourceUnavailableError(
            "playwright is required for audit_html_frames(); install playwright and chromium"
        ) from exc

    page_url, raw_html, implicit_roots = _resolve_html_source(html_source)
    props_payload = props or {}
    timeout_ms = int(timeout_seconds * 1000)
    sz = safe_zone or {"top": 0.06, "bottom": 0.06, "left": 0.05, "right": 0.05}

    frame_reports: list[dict[str, Any]] = []
    any_overflow = False
    any_safe_zone_violation = False
    failed_fonts: list[str] = []

    with sync_playwright() as pw:
        browser = _launch_chromium(pw, browser_executable_path=browser_executable_path)
        try:
            context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
            page = context.new_page()
            if block_external_requests:
                _install_sandbox_route(page, allowed_local_roots=[*implicit_roots, *allowed_local_roots])
            _load_page(page, page_url, raw_html, timeout_ms=timeout_ms)

            font_info = page.evaluate(
                """() => {
                    if (!document.fonts) return {loaded: [], failed: []};
                    const loaded = [];
                    const failed = [];
                    for (const f of document.fonts) {
                        if (f.status === 'loaded') loaded.push(f.family);
                        else if (f.status === 'error') failed.push(f.family);
                    }
                    return {loaded, failed};
                }"""
            )
            failed_fonts = sorted(set(font_info.get("failed") or []))

            for frame_idx in frames:
                if int(frame_idx) < 0:
                    raise InputInvalidError(f"frame index must be >= 0, got {frame_idx}")
                _seek_frame(page, int(frame_idx), fps, props_payload)
                report = page.evaluate(
                    """([vw, vh, sz]) => {
                        const overflowNodes = [];
                        const safeViolations = [];
                        const minX = vw * (sz.left || 0);
                        const maxX = vw * (1 - (sz.right || 0));
                        const minY = vh * (sz.top || 0);
                        const maxY = vh * (1 - (sz.bottom || 0));

                        const root = document.documentElement;
                        if (root.scrollWidth > vw + 2 || root.scrollHeight > vh + 2) {
                            overflowNodes.push({
                                tag: 'html', id: '',
                                scrollW: root.scrollWidth, clientW: vw,
                                scrollH: root.scrollHeight, clientH: vh,
                            });
                        }

                        const checkEls = document.querySelectorAll('[data-overflow-check], .card, .text-block');
                        for (const el of checkEls) {
                            if (el.scrollHeight > el.clientHeight + 2 || el.scrollWidth > el.clientWidth + 2) {
                                overflowNodes.push({
                                    tag: el.tagName.toLowerCase(), id: el.id || '',
                                    scrollW: el.scrollWidth, clientW: el.clientWidth,
                                    scrollH: el.scrollHeight, clientH: el.clientHeight,
                                });
                            }
                        }

                        const safeEls = document.querySelectorAll('[data-safe-zone="true"], [data-safe-zone]');
                        for (const el of safeEls) {
                            const style = window.getComputedStyle(el);
                            if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') < 0.05) {
                                continue;
                            }
                            const r = el.getBoundingClientRect();
                            if (r.width === 0 || r.height === 0) continue;
                            if (r.left < minX - 1 || r.right > maxX + 1 || r.top < minY - 1 || r.bottom > maxY + 1) {
                                safeViolations.push({
                                    tag: el.tagName.toLowerCase(), id: el.id || '',
                                    rect: {
                                        left: Math.round(r.left), top: Math.round(r.top),
                                        right: Math.round(r.right), bottom: Math.round(r.bottom),
                                    },
                                });
                            }
                        }
                        return {overflowNodes, safeViolations};
                    }""",
                    [width, height, sz],
                )
                has_ov = bool(report["overflowNodes"])
                has_sz = bool(report["safeViolations"])
                any_overflow = any_overflow or has_ov
                any_safe_zone_violation = any_safe_zone_violation or has_sz
                frame_reports.append(
                    {
                        "frame": int(frame_idx),
                        "dom_overflow": has_ov,
                        "overflow_nodes": report["overflowNodes"],
                        "safe_zone_violation": has_sz,
                        "safe_zone_violations": report["safeViolations"],
                    }
                )
        finally:
            browser.close()

    return {
        "ok": (not any_overflow) and (not any_safe_zone_violation) and (not failed_fonts),
        "dom_overflow": any_overflow,
        "safe_zone_violation": any_safe_zone_violation,
        "failed_fonts": failed_fonts,
        "frames": frame_reports,
    }


def _alpha_encode_args(alpha_codec: str, crf: int) -> tuple[list[str], str]:
    """Return FFmpeg encode arguments and default file suffix for transparent alpha output."""
    if alpha_codec == "vp9":
        return (
            [
                "-c:v", "libvpx-vp9",
                "-pix_fmt", "yuva420p",
                "-auto-alt-ref", "0",
                "-b:v", "0",
                "-crf", str(crf),
            ],
            ".webm",
        )
    if alpha_codec == "qtrle":
        return (["-c:v", "qtrle", "-pix_fmt", "argb"], ".mov")
    if alpha_codec == "ffv1":
        return (["-c:v", "ffv1", "-level", "3", "-pix_fmt", "yuva420p"], ".mkv")
    raise InputInvalidError(
        f"Unsupported alpha_codec {alpha_codec!r}; expected one of 'vp9', 'qtrle', 'ffv1'"
    )


def _render_html_shard_worker(task: dict[str, Any]) -> str:
    """Top-level picklable worker for multi-process sharded render_html_frames (Windows/macOS/Linux safe)."""
    res = render_html_frames(
        task["html_source"],
        task["output_path"],
        width=task["width"],
        height=task["height"],
        fps=task["fps"],
        duration_frames=task["duration_frames"],
        start_frame=task["start_frame"],
        end_frame=task["end_frame"],
        props=task["props"],
        transparent=task["transparent"],
        alpha_codec=task["alpha_codec"],
        encoder=task["encoder"],
        webgl=task["webgl"],
        webgl_backend=task["webgl_backend"],
        block_external_requests=task["block_external_requests"],
        allowed_local_roots=task["allowed_local_roots"],
        browser_executable_path=task["browser_executable_path"],
        crf=task["crf"],
        preset=task["preset"],
        workers=1,
        timeout_seconds=task["timeout_seconds"],
        ffmpeg_bin=task["ffmpeg_bin"],
    )
    return str(res)


def render_html_frames(
    html_source: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    width: int,
    height: int,
    fps: int = 30,
    duration_frames: int,
    start_frame: int = 0,
    end_frame: int | None = None,
    props: dict[str, Any] | None = None,
    transparent: bool = False,
    alpha_codec: Literal["vp9", "qtrle", "ffv1"] = "vp9",
    encoder: Literal["auto", "nvenc", "videotoolbox", "qsv", "vaapi", "cpu"] = "cpu",
    webgl: bool = False,
    webgl_backend: Literal["auto", "swiftshader", "hardware"] = "auto",
    block_external_requests: bool = True,
    allowed_local_roots: Sequence[str | pathlib.Path] = (),
    browser_executable_path: str | pathlib.Path | None = None,
    crf: int = 18,
    preset: str = "medium",
    workers: int = 1,
    timeout_seconds: float = 300.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """用无头浏览器确定性步进 ``frame = start_frame..end_frame-1`` 渲染 HTML/SVG 动效视频（原子落盘）。

    前端页面只需可选暴露 ``window.seekFrame(frame, fps, props)``（支持 async）；
    区间渲染时始终传入全局帧号 ``range(start_frame, end_frame)`` 以保证局部重渲与分片并行相位一致。
    - ``encoder``：不透明视频编码后端（``"cpu"`` / ``"auto"`` / ``"nvenc"`` / ``"videotoolbox"`` / ``"qsv"`` / ``"vaapi"``）。
    - ``alpha_codec``：透明通道编码器（``"vp9"`` 默认网页交付；``"qtrle"`` / ``"ffv1"`` 极速数学无损中间层）。
    - ``workers``：并发 Chromium 分片进程数（``>1`` 时自动按帧切片并发渲染并 ``-c copy`` 无损拼合）。
    """
    ff = _require_bin(ffmpeg_bin)
    _validate_even_size(width, height)
    if fps <= 0 or duration_frames <= 0:
        raise InputInvalidError("fps and duration_frames must be positive integers")
    if workers <= 0:
        raise InputInvalidError("workers must be a positive integer")

    resolved_end = duration_frames if end_frame is None else end_frame
    if start_frame < 0 or resolved_end <= start_frame or resolved_end > duration_frames:
        raise InputInvalidError(
            f"Invalid frame range [{start_frame}, {resolved_end}) for duration_frames={duration_frames}"
        )

    out = pathlib.Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if transparent:
        encode_args, default_ext = _alpha_encode_args(alpha_codec, crf)
    else:
        encode_args = [
            *build_video_encode_args(
                encoder=encoder,
                crf=crf,
                preset=preset,
                pix_fmt="yuv420p",
                color_bt709=True,
                ffmpeg_bin=ff,
            ),
            "-movflags", "+faststart",
        ]
        default_ext = ".mp4"

    # Multi-process sharded rendering path (lossless -c copy concat)
    span = resolved_end - start_frame
    if workers > 1 and span >= 2:
        n_shards = min(workers, span)
        shard_ext = out.suffix or default_ext
        with tempfile.TemporaryDirectory(prefix=".html_shards_", dir=str(out.parent)) as shard_dir_str:
            shard_dir = pathlib.Path(shard_dir_str)
            tasks: list[dict[str, Any]] = []
            base_chunk, rem = divmod(span, n_shards)
            cursor = start_frame
            for idx in range(n_shards):
                length = base_chunk + (1 if idx < rem else 0)
                s_end = cursor + length
                shard_path = shard_dir / f"shard_{idx:03d}{shard_ext}"
                tasks.append(
                    {
                        "html_source": str(html_source) if isinstance(html_source, pathlib.Path) else html_source,
                        "output_path": str(shard_path),
                        "width": width,
                        "height": height,
                        "fps": fps,
                        "duration_frames": duration_frames,
                        "start_frame": cursor,
                        "end_frame": s_end,
                        "props": props,
                        "transparent": transparent,
                        "alpha_codec": alpha_codec,
                        "encoder": encoder,
                        "webgl": webgl,
                        "webgl_backend": webgl_backend,
                        "block_external_requests": block_external_requests,
                        "allowed_local_roots": [str(r) for r in allowed_local_roots],
                        "browser_executable_path": (
                            str(browser_executable_path) if browser_executable_path is not None else None
                        ),
                        "crf": crf,
                        "preset": preset,
                        "timeout_seconds": timeout_seconds,
                        "ffmpeg_bin": ff,
                    }
                )
                cursor = s_end

            with ProcessPoolExecutor(max_workers=n_shards) as pool:
                shard_paths = list(pool.map(_render_html_shard_worker, tasks))

            concat_list = shard_dir / "concat.txt"
            lines = []
            for sp in shard_paths:
                escaped = str(pathlib.Path(sp).resolve()).replace("\\", "/").replace("'", "'\\''")
                lines.append(f"file '{escaped}'")
            concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

            tmp = _atomic_tmp_path(out, suffix=shard_ext)
            try:
                concat_cmd = [
                    ff, "-y", "-v", "error",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat_list),
                    "-c", "copy",
                ]
                if not transparent and shard_ext.lower() == ".mp4":
                    concat_cmd.extend(["-movflags", "+faststart"])
                concat_cmd.append(str(tmp))
                proc = subprocess.run(concat_cmd, capture_output=True, timeout=timeout_seconds, check=False)
                if proc.returncode != 0:
                    err_msg = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[-600:]
                    raise ContractViolationError(f"render_html_frames shard concat failed: {err_msg}")
                os.replace(tmp, out)
                return out
            finally:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SourceUnavailableError(
            "playwright is required for render_html_frames(); install playwright and chromium"
        ) from exc

    page_url, raw_html, implicit_roots = _resolve_html_source(html_source)
    tmp = _atomic_tmp_path(out, suffix=out.suffix or default_ext)
    props_payload = props or {}
    timeout_ms = int(timeout_seconds * 1000)
    launch_args = _build_webgl_args(webgl, webgl_backend)

    cmd = [
        ff, "-y", "-v", "error",
        "-f", "image2pipe", "-vcodec", "png", "-framerate", str(fps),
        "-i", "-",
        *encode_args,
        str(tmp),
    ]

    try:
        with tempfile.TemporaryFile() as stderr_file:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=stderr_file)
            assert proc.stdin is not None
            try:
                with sync_playwright() as pw:
                    browser = _launch_chromium(
                        pw,
                        launch_args=launch_args,
                        browser_executable_path=browser_executable_path,
                    )
                    try:
                        context = browser.new_context(
                            viewport={"width": width, "height": height},
                            device_scale_factor=1,
                        )
                        page = context.new_page()
                        if block_external_requests:
                            _install_sandbox_route(page, allowed_local_roots=[*implicit_roots, *allowed_local_roots])
                        _load_page(page, page_url, raw_html, timeout_ms=timeout_ms)

                        for frame_idx in range(start_frame, resolved_end):
                            _seek_frame(page, frame_idx, fps, props_payload)
                            png_bytes = page.screenshot(type="png", omit_background=transparent)
                            try:
                                proc.stdin.write(png_bytes)
                            except (BrokenPipeError, OSError):
                                # ffmpeg exited early; stop feeding and surface its stderr below.
                                break
                    finally:
                        browser.close()
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

            proc.wait(timeout=timeout_seconds)
            stderr_file.seek(0)
            stderr_bytes = stderr_file.read()
            if proc.returncode != 0:
                err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()[-600:]
                raise ContractViolationError(f"render_html_frames ffmpeg failed: {err_msg}")
            os.replace(tmp, out)
            return out
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise BudgetExceededError(f"render_html_frames timed out after {timeout_seconds}s") from exc
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
