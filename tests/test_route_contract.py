from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cdk_exposes_every_public_evidence_and_observatory_dispatch_route():
    stack = (ROOT / "infra" / "mesa_stack.py").read_text(encoding="utf-8")
    api = (ROOT / "src" / "mesa" / "api.py").read_text(encoding="utf-8")

    assert 'api.root.add_resource("observatory")' in stack
    assert 'observatory.add_method(' in stack
    assert 'api.root.add_resource("public").add_resource("evidence")' in stack
    assert 'public_reference = public_evidence.add_resource("{reference}")' in stack
    assert 'public_reference.add_method("GET", integration)' in stack
    assert 'public_reference.add_resource("revoke").add_method(' in stack
    assert 'operation.add_resource("public-evidence").add_method(' in stack

    assert 'path == "/observatory"' in api
    assert 'path.endswith("/public-evidence")' in api
    assert 'path.startswith("/public/evidence/")' in api
    assert 'path.endswith("/revoke")' in api
