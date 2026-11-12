"""The official HL7 FHIR validator as an export gate.

No bundle leaves the app unless the validator reports zero errors. Runs the
validator jar with its own Java (JDK 17+), offline after the FHIR R4 core package
is in ~/.fhir/packages.
"""

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from clinic_sidecar.platform_tools import find_java, validator_jar



@dataclass
class Issue:
    severity: str  # fatal | error | warning | information
    location: str
    message: str


@dataclass
class ValidationReport:
    valid: bool
    errors: list[Issue]
    warnings: list[Issue]


class ValidatorUnavailable(RuntimeError):
    pass


def find_validator() -> tuple[str, Path]:
    jar = validator_jar()
    java = find_java()
    if java is None or not jar.exists():
        raise ValidatorUnavailable(
            f"HL7 validator not set up (java: {java or 'JDK 17+ not found'}, jar: {jar}). "
            "Install a JDK 17+ and put validator_cli.jar there (see README, Setup)."
        )
    return java, jar


def validate(bundle: dict) -> ValidationReport:
    java, jar = find_validator()
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "bundle.json"
        out = Path(tmp) / "outcome.json"
        src.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            [java, "-jar", str(jar), str(src), "-version", "4.0.1", "-output", str(out)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if not out.exists():
            raise ValidatorUnavailable(f"Validator produced no result: {proc.stdout[-500:]} {proc.stderr[-500:]}")
        outcome = json.loads(out.read_text(encoding="utf-8"))
    issues = [
        Issue(
            severity=i.get("severity", ""),
            location=", ".join(i.get("expression", []) or i.get("location", [])),
            message=i.get("details", {}).get("text") or i.get("diagnostics", ""),
        )
        for i in outcome.get("issue", [])
    ]
    errors = [i for i in issues if i.severity in ("error", "fatal")]
    warnings = [i for i in issues if i.severity == "warning"]
    return ValidationReport(valid=not errors, errors=errors, warnings=warnings)


def validator_available() -> bool:
    try:
        find_validator()
        return True
    except ValidatorUnavailable:
        return False
