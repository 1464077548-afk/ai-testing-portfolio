"""契约版本锁：拉取官方 OpenAPI、转成 JSON、锁定版本与指纹。

CI 用法（跑任何测试之前）：

    python tools/contract_lock.py --verify --expect-version 19.0.1

更新契约（需要人工评审后执行，会重写锁文件）：

    python tools/contract_lock.py --fetch --version 19.0.1

为什么锁的是 sha256 + 规范指纹，而不只是文件名：
    文件名带版本也挡不住有人把内容替换成另一版。哈希保证字节不变，
    路径数 / 操作数 / definition 数 / 可校验操作数保证「契约范围」不变，
    `--expect-version` 保证连锁文件自己都没被改成别的版本。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from gqa.contract.patches import (  # noqa: E402
    PATCHES_PATH,
    UPSTREAM_PATH,
    PatchError,
    apply_patches,
    canonical_json,
)
from gqa.contract.spec import (  # noqa: E402
    LOCK_PATH,
    SOURCE_URL_TMPL,
    SOURCE_YAML,
    SPEC_PATH,
    build_lock,
    verify_lock,
)

DOCS = ROOT / "docs"


def _yaml_loader():
    try:
        import yaml

        return yaml.CSafeLoader
    except (ImportError, AttributeError):
        import yaml

        return yaml.SafeLoader


def _download(version: str, dest: Path) -> bytes:
    ref = f"v{version}-ee"
    url = SOURCE_URL_TMPL.format(ref=ref)
    print(f"[fetch] {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "gitlab-qa/contract-lock"})
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
        data = resp.read()
    if not data.lstrip().startswith(b"#") and b"swagger" not in data[:2000]:
        raise ValueError("下载内容不像是 Swagger 规范，已中止（避免写坏锁文件）")
    dest.write_bytes(data)
    return data


def do_fetch(version: str, offline: bool) -> int:
    import yaml

    DOCS.mkdir(parents=True, exist_ok=True)
    target = DOCS / f"openapi_v2_{version}.yaml"

    if offline:
        if not SOURCE_YAML.is_file():
            print(f"[fetch] 离线模式但找不到源 YAML：{SOURCE_YAML}", file=sys.stderr)
            return 1
        data = SOURCE_YAML.read_bytes()
        if target != SOURCE_YAML:
            target.write_bytes(data)
        print(f"[fetch] 离线复用 {SOURCE_YAML.name}")
    else:
        try:
            data = _download(version, target)
        except Exception as exc:  # noqa: BLE001
            if not SOURCE_YAML.is_file():
                print(f"[fetch] 下载失败且无本地存档：{exc}", file=sys.stderr)
                return 1
            print(f"[fetch] 下载失败（{exc}），回退本地存档 {SOURCE_YAML.name}")
            data = SOURCE_YAML.read_bytes()
            if target != SOURCE_YAML:
                target.write_bytes(data)

    spec = yaml.load(data.decode("utf-8"), Loader=_yaml_loader())
    if not isinstance(spec, dict) or "paths" not in spec:
        print("[fetch] 解析结果缺少 paths，已中止", file=sys.stderr)
        return 1

    # 先原样落盘官方 JSON（运行时读 JSON 比每次解析 2.3MB YAML 快一个数量级），
    # 再把人工评审过的补丁应用上去生成运行时契约。原文单独留档并进锁，
    # CI 才能复算「原文 + 补丁 == 运行时契约」，防止补丁被偷偷扩大。
    UPSTREAM_PATH.write_bytes(canonical_json(spec))
    try:
        patches = json.loads(PATCHES_PATH.read_text(encoding="utf-8"))
        upstream_sha = hashlib.sha256(UPSTREAM_PATH.read_bytes()).hexdigest()
        if patches.get("spec_gitlab_version") != version:
            raise PatchError(
                f"补丁绑定的版本 {patches.get('spec_gitlab_version')!r} "
                f"与本次拉取的 {version!r} 不一致"
            )
        if patches.get("upstream_sha256") != upstream_sha:
            raise PatchError(
                f"补丁绑定的 upstream_sha256 与本次拉取的原文不一致："
                f"{patches.get('upstream_sha256')} != {upstream_sha}。"
                "上游文档可能已更新，请重新评审补丁。"
            )
        runtime = apply_patches(spec, patches)
    except (OSError, ValueError, PatchError) as exc:
        print(f"[fetch] 补丁校验失败：{exc}", file=sys.stderr)
        return 1
    SPEC_PATH.write_bytes(canonical_json(runtime))

    lock = build_lock(
        runtime,
        gitlab_version=version,
        source_ref=f"v{version}-ee",
        json_path=SPEC_PATH,
        yaml_path=target,
        upstream_path=UPSTREAM_PATH,
        patches_path=PATCHES_PATH,
    )

    LOCK_PATH.write_text(
        json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[fetch] {SPEC_PATH.name}: {SPEC_PATH.stat().st_size:,} bytes")
    print(f"[fetch] 路径 {lock['path_count']} / 操作 {lock['operation_count']} / "
          f"definition {lock['definition_count']} / "
          f"可契约校验 {lock['contractable_operations']}")
    print(f"[fetch] 官方原文 sha256 {lock['upstream_sha256']}")
    print(f"[fetch] 已应用补丁 {lock['patch_count']} 处（docs/openapi-patches.json）")
    print(f"[fetch] 运行时契约 sha256 {lock['sha256']}")
    print(f"[fetch] 锁文件 {LOCK_PATH.name} 已更新（GitLab {version}）")
    return 0


def do_verify(expect_version: str | None) -> int:
    problems = verify_lock(expect_version=expect_version)
    if problems:
        print("[verify] 契约版本校验未通过：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("\n契约文件是流水线基准，不允许静默变更。", file=sys.stderr)
        print("确认变更经过评审后执行：python tools/contract_lock.py --fetch --version <版本>",
              file=sys.stderr)
        return 1
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    print(f"[verify] OK  GitLab {lock['gitlab_version']} ({lock['source_ref']})")
    print(f"[verify]     {lock['path_count']} 路径 / {lock['operation_count']} 操作 / "
          f"{lock['contractable_operations']} 可契约校验")
    print(f"[verify]     sha256 {lock['sha256'][:16]}…  绑定版本未被改动")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="GitLab OpenAPI 契约版本锁")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--fetch", action="store_true", help="拉取官方规范并重建锁")
    g.add_argument("--verify", action="store_true", help="校验契约文件与锁一致（CI 用）")
    ap.add_argument("--version", default="19.0.1", help="绑定的 GitLab 版本（--fetch 用）")
    ap.add_argument("--expect-version", default=None,
                    help="--verify 时额外断言锁文件绑定的是这个版本")
    ap.add_argument("--offline", action="store_true",
                    help="--fetch 时不联网，直接复用仓库里的源 YAML")
    args = ap.parse_args()
    if args.fetch:
        return do_fetch(args.version, args.offline)
    return do_verify(args.expect_version)


if __name__ == "__main__":
    raise SystemExit(main())
