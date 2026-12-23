from pathlib import Path
from statistics import mean, median

from storage import load_chapters


ROOT = Path(__file__).resolve().parent

def main() -> int:
    chapters = load_chapters(ROOT / "output")
    if not chapters:
        print("No extracted chapters found in output")
        return 1
    chapters.sort(key=lambda chapter: chapter["word_count"])
    counts = [chapter["word_count"] for chapter in chapters]

    print(f"Total:   {len(chapters)}")
    print(f"Words:   {sum(counts):,}")
    print(f"Min:     {min(counts)}")
    print(f"Max:     {max(counts)}")
    print(f"Mean:    {mean(counts):.0f}")
    print(f"Median:  {median(counts):.0f}")

    print("\n5 shortest chapters:")
    for chapter in chapters[:5]:
        print(chapter["id"], chapter["title"], chapter["word_count"])

    print("\n5 longest chapters:")
    for chapter in chapters[-5:][::-1]:
        print(chapter["id"], chapter["title"], chapter["word_count"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
