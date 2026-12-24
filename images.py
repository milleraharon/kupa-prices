"""Find a free picture for each product, by its barcode. Runs once a week in GitHub Actions.

The pictures are from Open Food Facts and its sister projects (CC BY-SA). Their full export is read as a stream, and
only the file name of each picture is kept: images.json is {"items": {barcode: letter of the project + file name}}.
Usage: python3 images.py --prices <folder of the price lists> --previous <folder> --out <folder>
"""
import argparse
import gzip
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECTS = {"f": "openfoodfacts", "b": "openbeautyfacts", "p": "openproductsfacts", "a": "openpetfoodfacts"}
USER_AGENT = "kupa-prices/1.0 (weekly picture list)"
FILE_RE = re.compile(r"(front_[a-z]{2}\.\d{1,6})\.(?:200|400)\.jpg")
MAX_SHRINK = 0.30  # A project that lost more than this share of its pictures keeps the previous list.
MIN_TO_COMPARE = 20


def real_barcode(code: str) -> bool:
    """A barcode that means the same product everywhere: valid check digit, and not a number that a shop gave itself."""
    if not (code.isascii() and code.isdigit() and 8 <= len(code) <= 14):
        return False
    digits = [int(d) for d in code.zfill(14)]
    if (10 - sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(digits[:13])) % 10) % 10 != digits[13]:
        return False
    return not (len(code) in (8, 12, 13) and code[0] == "2")


def folder(code: str) -> str:
    full = code.zfill(13)
    return f"{full[:3]}/{full[3:6]}/{full[6:9]}/{full[9:]}"


def read_export(lines, wanted: set[str], host: str) -> dict[str, str]:
    """{barcode: file name} from the tab separated export. The first picture of a barcode wins."""
    lines = iter(lines)
    header = next(lines).decode("utf-8").rstrip("\r\n").split("\t")
    code_at, image_at = header.index("code"), header.index("image_small_url")
    if code_at != 0:
        raise ValueError("the code is not the first column")
    found = {}
    for line in lines:
        code = line[:line.find(b"\t")].decode("ascii", "replace").strip().lstrip("0")
        if code not in wanted or code in found:
            continue
        fields = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
        url = fields[image_at] if len(fields) == len(header) else ""
        base, _, name = url.rpartition("/")
        match = FILE_RE.fullmatch(name)
        if match and base == f"https://images.{host}.org/images/products/{folder(code)}":
            found[code] = match.group(1)
    return found


def download(host: str, wanted: set[str]) -> dict[str, str]:
    url = f"https://static.{host}.org/data/en.{host}.org.products.csv.gz"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as resp, gzip.open(resp) as lines:
        return read_export(lines, wanted, host)


def refresh(letter: str, wanted: set[str], old: dict[str, str], fetch=download) -> tuple[dict[str, str], str]:
    """The pictures of one project, new or previous, and what happened."""
    before = {c: v for c, v in old.items() if v[0] == letter}
    try:
        new = {c: letter + v for c, v in fetch(PROJECTS[letter], wanted).items()}
    except Exception as err:  # Network, broken file, changed format: the previous pictures stay.
        return before, f"failed: {type(err).__name__}: {err}"[:300]
    # Products come and go in the price lists. Only what is still sold is compared.
    still = sum(c in wanted for c in before)
    if still >= MIN_TO_COMPARE and len(new) < still * (1 - MAX_SHRINK):
        return before, f"refused: {still} pictures became {len(new)}"
    return new, "ok"


def build(wanted: set[str], old: dict[str, str], fetch=download) -> tuple[dict[str, str], dict]:
    with ThreadPoolExecutor(len(PROJECTS)) as pool:
        results = list(pool.map(lambda letter: refresh(letter, wanted, old, fetch), PROJECTS))
    items, status = {}, {}
    for (letter, host), (pictures, result) in zip(PROJECTS.items(), results):
        status[host] = {"result": result, "pictures": len(pictures)}
        items = {**pictures, **items}  # The first project wins when a barcode is in two of them.
    return dict(sorted(items.items())), status


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--prices", type=Path, required=True)
    args.add_argument("--previous", type=Path, required=True)
    args.add_argument("--out", type=Path, required=True)
    opts = args.parse_args()
    codes = set()
    for branch in json.loads((ROOT / "stores.json").read_text(encoding="utf-8")):
        codes |= json.loads((opts.prices / f"{branch['id']}.json").read_text(encoding="utf-8"))["items"].keys()
    wanted = {c for c in codes if real_barcode(c)}
    previous = opts.previous / "images.json"
    old = json.loads(previous.read_text(encoding="utf-8"))["items"] if previous.exists() else {}
    items, status = build(wanted, old)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    opts.out.mkdir(parents=True, exist_ok=True)
    data = {"updated": now, "source": "Open Food Facts, Open Beauty Facts, Open Products Facts, Open Pet Food Facts",
            "license": "Pictures: CC BY-SA. Database: ODbL.", "items": items}
    (opts.out / "images.json").write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    report = {"runAt": now, "products": len(codes), "barcodes": len(wanted), "pictures": len(items), "projects": status}
    (opts.out / "status.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
