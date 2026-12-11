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

def test_aws_deployment_is_pinned_to_production_branch_account_region_and_role():
    workflow = (ROOT / ".github" / "workflows" / "deploy-aws.yml").read_text(encoding="utf-8")

    assert '[[ "${GITHUB_REF}" == "refs/heads/main" ]]' in workflow
    assert '[[ "$AWS_ACCOUNT_ID" == "206678448700" ]]' in workflow
    assert '[[ "$AWS_REGION" == "us-east-1" ]]' in workflow
    assert '[[ "$AWS_ROLE_NAME" == "MESA-GitHubDeployRole" ]]' in workflow
    assert 'DEPLOY-MESA-TO-206678448700' in workflow
    assert "cdk bootstrap" not in workflow


def test_all_mesa_surfaces_use_one_canonical_logo_asset():
    pages = [
        (ROOT / "web" / "index.html").read_text(encoding="utf-8"),
        (ROOT / "web" / "operations.html").read_text(encoding="utf-8"),
        (ROOT / "web" / "evidence.html").read_text(encoding="utf-8"),
    ]
    for page in pages:
        assert 'class="brand-logo" src="./mesa-logo.svg" alt="MESA"' in page
    assert not any("brand-mark" in page for page in pages)
    assert (ROOT / "web" / "mesa-logo.svg").is_file()


def test_operations_has_editorial_guest_entry_and_auth_gated_workspace():
    operations = (ROOT / "web" / "operations.html").read_text(encoding="utf-8")
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    styles = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")

    assert 'id="guest-welcome"' in operations
    assert 'id="guest-sign-in"' in operations
    assert 'class="brand-logo" src="./mesa-logo.svg" alt="MESA"' in operations
    assert 'document.body.classList.toggle("is-guest", !session)' in app
    assert 'byId("guest-sign-in").addEventListener("click"' in app
    assert 'body.is-guest .view{display:none!important}' in styles
    assert 'Playfair+Display' in operations
    assert 'Manrope' in operations


def test_guest_entry_is_visible_before_async_initialization_and_respects_auth_config():
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert 'document.body.classList.toggle("is-guest", !session)' in app
    assert 'byId("guest-sign-in").disabled = !authConfigReady()' in app
