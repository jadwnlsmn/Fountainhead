"""Build step (build.bat): the version lives only in fountainhead.py (APP_VERSION). This writes it into
version.txt (the exe's file properties) and prints it, for the installer's name and version."""
import re
from pathlib import Path

here = Path(__file__).parent
v = re.search(r'^APP_VERSION = "(\d+)\.(\d+)\.(\d+)"', (here / "fountainhead.py").read_text("utf-8"), re.M)
if not v:
    raise SystemExit('APP_VERSION = "X.Y.Z" not found in fountainhead.py')
nums, text = ", ".join(v.groups()) + ", 0", ".".join(v.groups())
f = here / "version.txt"
t = re.sub(r"\d+, \d+, \d+, \d+", nums, f.read_text("utf-8"))
t = re.sub(r"(StringStruct\('(?:File|Product)Version', ')[^']*", lambda m: m[1] + text, t)
f.write_text(t, "utf-8")
print(text)
