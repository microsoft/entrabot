import sys
from pathlib import Path

# The plugin is not an installed package; make `adfc` importable from the plugin root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
