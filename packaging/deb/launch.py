#!/usr/bin/python3 -BEs

import os
from pathlib import Path

from smeni_layout import APP_SLUG
from smeni_layout.__main__ import main

os.environ["SMENI_LAYOUT_LAUNCHER"] = str(Path(__file__).resolve().parents[2] / "bin" / APP_SLUG)
raise SystemExit(main())
