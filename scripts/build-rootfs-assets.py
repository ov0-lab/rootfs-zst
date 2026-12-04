#!/usr/bin/env python3
"""按 rootfs-recommended.json 构建 rootfs zst 资产，仅当条目版本变化时重打包。

"""
import argparse, hashlib, json, os, subprocess, sys
from datetime import datetime, timezone

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RECOMMENDED_PATH = os.path.join(REPO_ROOT, "rootfs-recommended.json")
PREV_ASSETS_PATH = os.path.join(REPO_ROOT, "data", "assets-rootfs.json")
OUT_JSON = os.path.join(REPO_ROOT, "data", "assets-rootfs.json")
OUT_DIR = os.path.join(REPO_ROOT, "out")
UA = "aicode-rootfs-build"
TARGET_ABIS = ["arm64", "x86_64"]


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def build_url(base, path_template, abi_name):
    return base + "/" + path_template.replace("{abi}", abi_name)


def decompress_cmd(url):
    """按上游扩展名选解压命令，输出 tar 流到 stdout。"""
    if url.endswith(".tar.xz"):
        return f"curl -fsSL --retry 3 --retry-delay 5 -A '{UA}' '{url}' | xz -dc"
    return f"curl -fsSL --retry 3 --retry-delay 5 -A '{UA}' '{url}' | gunzip -c"


def download_and_recompress(distro, version, abi, url, out_dir):
    name = f"{distro}-{version}-{abi}.tar.zst"
    out_path = os.path.join(out_dir, name)
    cmd = f"set -o pipefail; {decompress_cmd(url)} | zstd -19 -T0 -q -o '{out_path}'"
    subprocess.run(["bash", "-c", cmd], check=True)
    h = hashlib.sha256()
    with open(out_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return name, h.hexdigest(), os.path.getsize(out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    args = ap.parse_args()

    cfg = load_json(RECOMMENDED_PATH)
    if not cfg:
        sys.exit(f"缺少 {RECOMMENDED_PATH}")
    prev = load_json(PREV_ASSETS_PATH, {"images": []})
    prev_map = {(i["distro"], i["branch"], i["arch"]): i for i in prev.get("images", [])}

    os.makedirs(OUT_DIR, exist_ok=True)
    new_images, to_build = [], []

    for img in cfg["images"]:
        distro, branch, version = img["distro"], img["branch"], img["version"]
        for abi in TARGET_ABIS:
            key = (distro, branch, abi)
            old = prev_map.get(key)
            if old and old.get("version") == version:
                continue
            to_build.append((img, abi, key))

    if not to_build:
        print("所有推荐分支版本未变，无需构建。")
    else:
        for img, abi, key in to_build:
            distro, branch, version = img["distro"], img["branch"], img["version"]
            abi_name = cfg["abiNames"][distro][abi]
            url = build_url(cfg["sources"][distro], img["path"], abi_name)
            print(f"构建：{distro} {version} {abi} <- {url}")
            try:
                name, sha, size = download_and_recompress(distro, version, abi, url, OUT_DIR)
            except subprocess.CalledProcessError as e:
                print(f"✗ 失败：{distro} {version} {abi}: {e}")
                sys.exit(1)
            new_images.append({
                "distro": distro, "branch": branch, "version": version, "arch": abi,
                "assetName": name, "sizeBytes": size, "sha256": sha,
            })
            print(f"  ✓ {name}  {size/1e6:.1f}MB")

    # 合并：保留未变更的旧条目 + 本次新建的
    built_keys = {(i["distro"], i["branch"], i["arch"]) for i in new_images}
    merged = [i for i in prev.get("images", [])
              if (i["distro"], i["branch"], i["arch"]) not in built_keys]
    merged.extend(new_images)
    # 只保留仍在推荐清单里的条目（清单删掉的分支，清单里也不再出现）
    recommended_keys = {(i["distro"], i["branch"]) for i in cfg["images"]}
    merged = [i for i in merged if (i["distro"], i["branch"]) in recommended_keys]
    merged.sort(key=lambda i: (i["distro"], i["branch"], i["arch"]))

    tag = cfg.get("releaseTag", "rootfs-latest")
    for i in merged:
        i["downloadUrl"] = (f"https://github.com/{args.repo}/releases/download/{tag}/{i['assetName']}"
                            if args.repo else "")

    payload = {
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "releaseTag": tag,
        "releaseUrl": f"https://github.com/{args.repo}/releases/tag/{tag}" if args.repo else "",
        "images": merged,
    }
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"已写出 {OUT_JSON}（{len(merged)} 条目，本次构建 {len(new_images)} 个）")


if __name__ == "__main__":
    main()