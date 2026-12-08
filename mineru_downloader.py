import http.client
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from urllib.parse import urlsplit
from urllib.request import urlopen
import zipfile

HOST = "cdn-mineru.openxlab.org.cn"
LOG = Path(os.environ["APPDATA"]) / "minerU/logs/main.log"


def tasks():
    found = {}
    name = date = ""
    with LOG.open(encoding="utf-8", errors="replace") as log:
        for line in log:
            if line.startswith("[20"):
                date, name = line[1:20], ""
            m = re.match(r"""\s*file_name: ['"](.*)['"],?\s*$""", line)
            if m:
                name = m[1]
            m = re.match(r"""\s*full_zip_url: ['"](https://[^'"\s]+)['"]""", line)
            if m and name:
                u = urlsplit(m[1])
                if u.scheme == "https" and u.netloc == HOST and u.path.endswith(".zip"):
                    found[m[1]] = (date, name, m[1])
    return list(reversed(found.values()))


def download(url, target):
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc != HOST or not u.path.endswith(".zip"):
        raise ValueError("下载地址不符合预期。")
    with urlopen("https://dns.alidns.com/resolve?name=" + HOST + "&type=A", timeout=10) as r:
        ips = [x["data"] for x in json.load(r).get("Answer", []) if x["type"] == 1]
    for ip in ips[:4]:
        if not ipaddress.IPv4Address(ip).is_global:
            continue
        conn = http.client.HTTPSConnection(HOST, timeout=15)
        # Only change the socket destination. Keep the hostname for TLS and HTTP.
        conn._create_connection = lambda addr, timeout, source: socket.create_connection(
            (ip, addr[1]), timeout, source)
        try:
            conn.request("GET", u.path + ("?" + u.query if u.query else ""))
            response = conn.getresponse()
            if response.status in (403, 404, 410):
                raise ValueError("下载链接已失效或无权访问，请在 MinerU 中取得新结果。")
            if response.status != 200:
                continue
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                part = Path(tmp) / "result.zip"
                with part.open("wb") as out:
                    shutil.copyfileobj(response, out)
                with zipfile.ZipFile(part) as z:
                    if sum(x.file_size for x in z.infolist()) > shutil.disk_usage(tmp).free:
                        raise ValueError("压缩包展开大小超过剩余空间。")
                    if not z.namelist() or z.testzip() is not None:
                        raise ValueError("压缩包校验失败。")
                part.rename(target)  # Windows refuses to replace an existing file.
            return
        except (ConnectionError, TimeoutError, http.client.HTTPException, zipfile.BadZipFile):
            continue
        finally:
            conn.close()
    raise ValueError("未能从下载节点取得完整 ZIP，请稍后重试。")


CONFIG = Path(os.environ["LOCALAPPDATA"]) / "MinerUBackupDownloader" / "folder.txt"
DEFAULT = Path.home() / "Downloads" / "MinerU"


def load_folder():
    try:
        path = Path(CONFIG.read_text(encoding="utf-8").strip())
        if path.is_absolute():
            return path
    except (OSError, ValueError):
        pass
    return DEFAULT


def next_zip(folder, name):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(name).stem)[:110].strip(" .") or "文档"
    base = stem + "-MinerU"
    target = folder / (base + ".zip")
    n = 1
    while target.exists() or target.with_suffix("").exists():
        target = folder / f"{base} ({n}).zip"
        n += 1
    return target


PREFS = CONFIG.with_name("options.json")


def load_options():
    try:
        data = json.loads(PREFS.read_text("utf8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def leftovers(url, name, folder):
    # Require both log paths and a failed download for this exact ZIP.
    if not folder.is_dir() or folder.is_junction() or folder.is_symlink():
        return []
    folder = folder.resolve()
    zipname = Path(urlsplit(url).path).name
    uid = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
    record = re.compile(r"\btemId (\d{13}" + uid + r") +(zipFilePath|outputDir|download failed:|unzip failed:) *(.*)")
    seen = {}
    with LOG.open(encoding="utf8", errors="replace") as log:
        for line in log:
            match = record.search(line)
            if match:
                key, field, value = match.groups()
                seen.setdefault(key, {})[field] = value.strip()
    for key, row in reversed(seen.items()):
        if not ("download failed:" in row or "unzip failed:" in row):
            continue
        out = Path(row.get("outputDir", ""))
        if (Path(row.get("zipFilePath", "")) == folder / key / zipname
                and out.parent == folder and re.fullmatch(re.escape(name) + "-" + uid, out.name)):
            return [folder / key, out]
    return []


def clean_empty(url, name, folder):
    try:
        paths = leftovers(url, name, folder)
    except (OSError, ValueError):
        return "未能核对日志，跳过清理。"
    removed = 0
    skipped = 0
    for path in paths:
        try:
            if path.is_symlink() or path.is_junction() or not path.is_dir():
                continue
            if path.resolve() != path or any(path.iterdir()):
                continue
            path.rmdir()  # Never recursively delete a logged directory.
            removed += 1
        except OSError:
            skipped += 1
    return (f"已清理 {removed} 个空目录。" if removed else "") + (f"{skipped} 个目录未能清理。" if skipped else "")


def unpack(target):
    import stat
    dest = target.with_suffix("")
    if dest.exists() or dest.is_symlink() or dest.is_junction():
        raise FileExistsError
    stage = Path(tempfile.mkdtemp(prefix=".mineru-", dir=target.parent))
    try:
        with zipfile.ZipFile(target) as z:
            entries = z.infolist()
            if not any(not x.is_dir() for x in entries):
                raise ValueError("压缩包为空。")
            if sum(x.file_size for x in entries) > shutil.disk_usage(stage).free:
                raise OSError("空间不足")
            for item in entries:
                parts = item.filename.rstrip("/").split("/")
                if (stat.S_ISLNK(item.external_attr >> 16) or any(
                        not part or part.endswith((" ", ".")) or Path(part).is_reserved()
                        or re.search(r'[<>:"\\|?*\x00-\x1f]', part) for part in parts)):
                    raise ValueError("压缩包内含不安全路径。")
                path = stage.joinpath(*parts)
                if not path.resolve().is_relative_to(stage.resolve()):
                    raise ValueError("路径越界。")
                if item.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(item) as inp, path.open("xb") as out:
                        shutil.copyfileobj(inp, out)
        stage.rename(dest)
        return dest
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def finish(target, url, name, extract, keep, clean):
    saved = target
    notes = []
    if extract:
        try:
            saved = unpack(target)
        except Exception:
            return target, "解压失败，已保留 ZIP。请检查空间、目录权限和压缩包内容。"
        if not keep:
            try:
                target.unlink()
            except OSError:
                notes.append("已解压，原 ZIP 未能移除。")
    if clean:
        notes.append(clean_empty(url, name, target.parent))
    return saved, " ".join(filter(None, notes))


def main():
    root = tk.Tk()
    root.title("MinerU 备用下载")
    root.geometry("800x550")
    frame = ttk.Frame(root, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="MinerU 解析结果下载", font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
    ttk.Label(frame, text="从本机 MinerU 日志读取结果链接。仅向阿里 DNS 查询下载域名，不上传文档。").pack(anchor="w", pady=8)
    folder = tk.StringVar(value=str(load_folder()))

    def choose():
        current = Path(folder.get())
        selected = filedialog.askdirectory(title="选择固定保存文件夹", mustexist=True,
            initialdir=current if current.is_dir() else Path.home() / "Downloads")
        if not selected:
            return
        try:
            with tempfile.TemporaryDirectory(dir=selected):
                pass
            CONFIG.parent.mkdir(parents=True, exist_ok=True)
            CONFIG.write_text(str(Path(selected)), encoding="utf-8")
        except OSError:
            messagebox.showerror("无法保存设置", "请检查写入权限，或选择其他文件夹。")
            return
        folder.set(str(Path(selected)))
        last[0] = None

    bar = ttk.Frame(frame)
    bar.pack(fill="x", pady=(0, 10))
    ttk.Label(bar, text="固定保存到").pack(side="left")
    ttk.Button(bar, text="选择保存文件夹", command=choose).pack(side="right")
    ttk.Entry(bar, textvariable=folder, state="readonly").pack(side="left", fill="x", expand=True, padx=8)
    last = [None]
    prefs = load_options()
    extract, keep, clean = [tk.BooleanVar(value=prefs.get(key, True) is not False)
                            for key in ("extract", "keep", "clean")]

    def update_options(write=True):
        keep_button.config(state="normal" if extract.get() else "disabled")
        if write:
            try:
                PREFS.parent.mkdir(exist_ok=True, parents=True)
                PREFS.write_text(json.dumps(dict(extract=extract.get(), keep=keep.get(), clean=clean.get())), "utf8")
            except OSError:
                messagebox.showwarning("设置", "本次选择已生效，但无法保存到下次启动。")

    def open_folder():
        path = last[0] or Path(folder.get())
        try:
            if path == DEFAULT:
                path.mkdir(parents=True, exist_ok=True)
            if not path.is_dir():
                raise FileNotFoundError
            os.startfile(str(path.resolve()))
        except OSError:
            messagebox.showerror("无法打开目录", "请检查文件夹是否存在，或重新选择保存位置。")

    options = ttk.Frame(frame)
    options.pack(fill="x", pady=(0, 10))
    controls = []
    for label, var in [("自动解压", extract), ("解压后保留 ZIP", keep), ("清理本任务遗留的空目录", clean)]:
        widget = ttk.Checkbutton(options, text=label, variable=var, command=update_options)
        widget.pack(side="left", padx=(0, 14))
        controls.append(widget)
    keep_button = controls[1]
    update_options(False)
    ttk.Button(options, text="打开保存目录", command=open_folder).pack(side="right")
    box = tk.Listbox(frame, font=("Microsoft YaHei UI", 10), activestyle="none", exportselection=False)
    box.pack(fill="both", expand=True)
    status = tk.StringVar()
    ttk.Label(frame, textvariable=status).pack(anchor="w", pady=8)
    rows, results = [], queue.Queue()

    def refresh():
        box.delete(0, "end")
        rows.clear()
        try:
            rows.extend(tasks())
        except OSError:
            status.set("无法读取 MinerU 日志，请确认使用的是本机桌面版。")
            return
        for date, name, _ in rows:
            box.insert("end", f"  {date}      {name}")
        if rows:
            box.selection_set(0)
        status.set(f"共 {len(rows)} 条记录，旧链接可能已过期。新任务解析完成后请刷新。")

    def save(save_as=False):
        if not box.curselection():
            return
        _, name, url = rows[box.curselection()[0]]
        dest = Path(folder.get())
        try:
            if not save_as:
                if dest == DEFAULT:
                    dest.mkdir(parents=True, exist_ok=True)
                if not dest.is_dir():
                    messagebox.showwarning("找不到保存文件夹", "请重新选择保存文件夹。")
                    return
            elif not dest.is_dir():
                dest = Path.home() / "Downloads"
            target = next_zip(dest, name)
            if save_as:
                file = filedialog.asksaveasfilename(initialfile=target.name,
                    initialdir=dest, defaultextension=".zip", filetypes=[("ZIP", "*.zip")])
                if not file:
                    return
                target = Path(file)
                if target.exists() or (extract.get() and target.with_suffix("").exists()) or target.suffix.lower() != ".zip":
                    messagebox.showwarning("请换个文件名", "请选择新的 ZIP 文件名，避免与已有文件或解压目录重名。")
                    return
        except OSError:
            messagebox.showerror("无法访问保存位置", "请重新选择可写入的文件夹。")
            return
        flags = extract.get(), keep.get(), clean.get()
        for widget in controls:
            widget.config(state="disabled")
        button.config(state="disabled")
        other.config(state="disabled")
        status.set("正在下载并校验压缩包，请稍候…")

        def worker():
            try:
                download(url, target)
                results.put(finish(target, url, name, *flags))
            except Exception as exc:
                results.put(str(exc) if type(exc) is ValueError else "下载失败，请检查网络、保存目录权限和磁盘空间。")

        def poll():
            if results.empty():
                root.after(150, poll)
                return
            result = results.get()
            for widget in controls:
                widget.config(state="normal")
            update_options(False)
            button.config(state="normal")
            other.config(state="normal")
            if isinstance(result, str):
                status.set(result)
                messagebox.showerror("下载失败", result)
            else:
                saved, note = result
                last[0] = target.parent
                status.set("已保存  " + saved.name)
                show = messagebox.showwarning if flags[0] and saved == target else messagebox.showinfo
                show("下载完成", str(saved) + ("\n" + note if note else ""))

        threading.Thread(target=worker, daemon=True).start()
        poll()

    ttk.Button(frame, text="刷新列表", command=refresh).pack(side="left")
    other = ttk.Button(frame, text="另存为…", command=lambda: save(True))
    other.pack(side="left", padx=8)
    button = ttk.Button(frame, text="下载到固定文件夹", command=save)
    button.pack(side="right")
    refresh()
    root.mainloop()


if __name__ == "__main__":
    main()
