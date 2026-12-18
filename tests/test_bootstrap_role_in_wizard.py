"""The installation action is chosen in the First Run Wizard, never by a bootstrap prompt."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_bootstrap_does_not_ask_for_roles():
    source = (ROOT / "bootstrap.sh").read_text(encoding="utf-8")
    assert "Select node role" not in source and "Additional roles:" not in source
    assert not re.search(r"read -r -p \"(Role|Additional)", source)
    assert 'applied_plan="$INSTALL_ROOT/config/deployment-plan.json"' in source
    assert 'NODE_KIND=setup_pending' in source
    assert "VERTEP_ROLE" not in source and "VERTEP_ADDITIONAL_ROLES" not in source
