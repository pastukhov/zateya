from pathlib import Path
import yaml

from backend.src.voice_gateway.knowledge.grounding import FACTS
from deploy.inventory import select


def test_inventory():
    root = Path(__file__).resolve().parents[1]
    compose = yaml.safe_load((root/'deploy/compose.production.yml').read_text())
    unit = (root/'deploy/zateya.service').read_text()
    docs = (root/'docs/architecture.md').read_text()
    assert select(compose, unit, docs) == set(FACTS)
    marker = 'SECRET_CANARY'
    compose['services'][marker] = {}
    compose['services']['backend']['environment'] = {'TOKEN':marker}
    assert select(compose, unit+marker, docs+marker) == set(FACTS)
    del compose['services']['postgres']
    assert select(compose, unit, docs) < set(FACTS)
