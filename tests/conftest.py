import sys
from pathlib import Path

# The code under test lives in ../scripts
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
