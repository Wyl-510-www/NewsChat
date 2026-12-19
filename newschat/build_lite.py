# 从仓库制作仅含课程代码、说明、测试与许可证的联调包。
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


# 读取受限路径并检查密钥示例，返回生成的压缩包位置。
def build() -> Path:
    root = Path(__file__).resolve().parent
    output = root.parent / "交付包" / "NewsChat-B-integration.zip"
    output.parent.mkdir(exist_ok=True)
    files = [root / name for name in (
        "start.cmd", "start.command", "launch.py", "requirements-lite.txt",
        "README.md", ".env.example", "lite_main.py", "web/index.html",
    )]
    # D 的公共测试依赖评分程序与合成样例，正式记录不得随包分发。
    if (root / "checks" / "test_eval_score.py").is_file():
        files.extend(root / "eval" / name for name in (
            "score.py", "example_records.csv", "records_template.csv", "README.md",
        ))
    for pattern in ("app/**/*.py", "checks/test_*.py", "b_tests/test_*.py", "docs/B/*.md"):
        files.extend(sorted(root.glob(pattern)))
    for line in (root / ".env.example").read_text(encoding="utf-8").splitlines():
        if "DEEPSEEK_API_KEY" in line and line.strip() != "DEEPSEEK_API_KEY=":
            raise ValueError("请检查密钥示例，密钥必须留空")
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.write(root.parent / "LICENSE", "LICENSE")
        for path in files:
            relative = path.relative_to(root)
            if path.resolve() != path or any(part.startswith(".") and part != ".env.example"
                                             for part in relative.parts):
                raise ValueError(f"请检查打包路径 {relative}")
            archive.write(path, f"newschat/{relative.as_posix()}")
    return output


if __name__ == "__main__":
    print(build())
