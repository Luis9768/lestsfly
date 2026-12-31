"""CLI script to generate updated ATS and Descriptive base resumes."""

from pathlib import Path

from app.documents.renderer import build_both_base_formats


def main() -> None:
    root = Path(__file__).resolve().parent
    outputs = build_both_base_formats(
        master_resume_path=root / "data" / "master_resume.json",
        output_dir=root / "outputs" / "base",
    )
    for mode, paths in outputs.items():
        print(f"[{mode}] PDF:  {paths['pdf']}")
        print(f"[{mode}] DOCX: {paths['docx']}")


if __name__ == "__main__":
    main()
