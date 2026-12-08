from pathlib import Path
import sys

# The repository has no root pyproject; the Windows wrapper runs from scripts/.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
