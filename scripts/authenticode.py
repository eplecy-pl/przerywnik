from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.parse
from dataclasses import dataclass
from pathlib import Path


DEFAULT_TIMESTAMP_URL = "https://timestamp.digicert.com"
ARTIFACT_SIGNING_TIMESTAMP_URL = "https://timestamp.acs.microsoft.com"
ARTIFACT_SIGNING_ENDPOINTS = {
    "https://brs.codesigning.azure.net",
    "https://cus.codesigning.azure.net",
    "https://eus.codesigning.azure.net",
    "https://jpe.codesigning.azure.net",
    "https://krc.codesigning.azure.net",
    "https://ncus.codesigning.azure.net",
    "https://neu.codesigning.azure.net",
    "https://plc.codesigning.azure.net",
    "https://scus.codesigning.azure.net",
    "https://swn.codesigning.azure.net",
    "https://weu.codesigning.azure.net",
    "https://wcus.codesigning.azure.net",
    "https://wus.codesigning.azure.net",
    "https://wus2.codesigning.azure.net",
    "https://wus3.codesigning.azure.net",
}
ARTIFACT_SIGNING_METADATA_KEYS = {
    "Endpoint",
    "CodeSigningAccountName",
    "CertificateProfileName",
    "CorrelationId",
    "ExcludeCredentials",
}
ARTIFACT_SIGNING_CREDENTIAL_NAMES = {
    "EnvironmentCredential",
    "WorkloadIdentityCredential",
    "ManagedIdentityCredential",
    "SharedTokenCacheCredential",
    "VisualStudioCredential",
    "VisualStudioCodeCredential",
    "AzureCliCredential",
    "AzurePowerShellCredential",
    "AzureDeveloperCliCredential",
    "InteractiveBrowserCredential",
}


@dataclass(frozen=True)
class AuthenticodeOptions:
    thumbprint: str = ""
    signtool_path: Path | None = None
    timestamp_url: str = ""
    artifact_signing_dlib: Path | None = None
    artifact_signing_metadata: Path | None = None


def normalize_thumbprint(value: str) -> str:
    thumbprint = "".join(str(value).split()).upper()
    if not re.fullmatch(r"[0-9A-F]{40}", thumbprint):
        raise ValueError("Odcisk certyfikatu Authenticode musi zawierać dokładnie 40 znaków hex.")
    return thumbprint


def validate_timestamp_url(value: str) -> str:
    url = str(value).strip()
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme.casefold() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Serwer znacznika czasu musi być prostym adresem HTTPS bez danych logowania.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Serwer znacznika czasu ma niepoprawny port.") from exc
    if port not in (None, 443):
        raise ValueError("Serwer znacznika czasu może używać wyłącznie portu 443.")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::443)?(?:/[A-Za-z0-9._~/%-]*)*", url):
        raise ValueError("Serwer znacznika czasu zawiera niedozwolone znaki.")
    return url


def _sdk_version_key(path: Path) -> tuple[int, ...]:
    parts = re.findall(r"\d+", path.parent.parent.name)
    return tuple(int(part) for part in parts)


def find_signtool(explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        resolved = explicit_path.expanduser().resolve()
        if resolved.is_file() and resolved.name.casefold() == "signtool.exe":
            return resolved
        raise FileNotFoundError("Jawna ścieżka nie wskazuje pliku SignTool.exe.")

    roots: list[Path] = []
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        value = os.environ.get(variable, "").strip()
        if value:
            roots.append(Path(value) / "Windows Kits" / "10" / "bin")
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        roots.append(
            Path(local_app_data)
            / "eplecy"
            / "ArtifactSigningTools"
            / "packages"
            / "Microsoft.Windows.SDK.BuildTools"
            / "bin"
        )
    roots.extend(
        [
            Path("C:/Program Files (x86)/Windows Kits/10/bin"),
            Path("C:/Program Files/Windows Kits/10/bin"),
        ]
    )
    candidates: list[Path] = []
    for root in roots:
        if root.is_dir():
            candidates.extend(root.glob("*/x64/signtool.exe"))
    existing = sorted({candidate.resolve() for candidate in candidates if candidate.is_file()}, key=_sdk_version_key, reverse=True)
    if existing:
        return existing[0]
    raise FileNotFoundError("Nie znaleziono x64 SignTool.exe z Windows SDK. Podaj --signtool-path.")


def find_artifact_signing_dlib(explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        resolved = explicit_path.expanduser().resolve()
        if resolved.is_file() and resolved.name.casefold() == "azure.codesigning.dlib.dll":
            return resolved
        raise FileNotFoundError("Jawna ścieżka nie wskazuje pliku Azure.CodeSigning.Dlib.dll.")

    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(
            Path(local_app_data)
            / "eplecy"
            / "ArtifactSigningTools"
            / "packages"
            / "Microsoft.ArtifactSigning.Client"
            / "bin"
            / "x64"
            / "Azure.CodeSigning.Dlib.dll"
        )
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        value = os.environ.get(variable, "").strip()
        if value:
            base = Path(value) / "Microsoft" / "ArtifactSigningClientTools" / "bin"
            candidates.extend([base / "Azure.CodeSigning.Dlib.dll", base / "x64" / "Azure.CodeSigning.Dlib.dll"])
    existing = sorted({candidate.resolve() for candidate in candidates if candidate.is_file()})
    if existing:
        return existing[0]
    raise FileNotFoundError(
        "Nie znaleziono x64 Azure.CodeSigning.Dlib.dll. Podaj --artifact-signing-dlib."
    )


def signing_mode(options: AuthenticodeOptions) -> str:
    has_thumbprint = bool(str(options.thumbprint).strip())
    has_dlib = options.artifact_signing_dlib is not None
    has_metadata = options.artifact_signing_metadata is not None
    if has_thumbprint and (has_dlib or has_metadata):
        raise ValueError("Wybierz jeden tryb podpisu: magazyn certyfikatów albo Azure Artifact Signing.")
    if has_dlib and not has_metadata:
        raise ValueError("Biblioteka Azure Artifact Signing wymaga równocześnie pliku metadata JSON.")
    if has_thumbprint:
        return "certificate-store"
    if has_metadata:
        return "azure-artifact-signing"
    raise ValueError("Brak kompletnej konfiguracji podpisu Authenticode.")


def validate_artifact_signing_metadata(path: Path) -> dict[str, object]:
    resolved = path.expanduser().resolve()
    if not resolved.is_file() or resolved.suffix.casefold() != ".json":
        raise FileNotFoundError("Metadata Azure Artifact Signing musi wskazywać istniejący plik JSON.")
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Metadata Azure Artifact Signing nie jest poprawnym JSON UTF-8.") from exc
    if not isinstance(payload, dict):
        raise ValueError("Metadata Azure Artifact Signing musi być obiektem JSON.")
    unknown = set(payload) - ARTIFACT_SIGNING_METADATA_KEYS
    if unknown:
        raise ValueError(f"Metadata Azure Artifact Signing zawiera nieobsługiwane pola: {sorted(unknown)}")
    required = {"Endpoint", "CodeSigningAccountName", "CertificateProfileName"}
    missing = required - set(payload)
    if missing:
        raise ValueError(f"Metadata Azure Artifact Signing nie zawiera pól: {sorted(missing)}")

    endpoint = str(payload["Endpoint"]).strip().rstrip("/").casefold()
    if endpoint not in ARTIFACT_SIGNING_ENDPOINTS:
        raise ValueError("Endpoint Azure Artifact Signing nie jest wspieraną oficjalną regionalną trasą HTTPS.")
    account = str(payload["CodeSigningAccountName"]).strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,22}[A-Za-z0-9]", account):
        raise ValueError("Nazwa konta Azure Artifact Signing musi mieć 3-24 znaki alfanumeryczne.")
    profile = str(payload["CertificateProfileName"]).strip()
    if (
        not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{3,98}[A-Za-z0-9]", profile)
        or "--" in profile
    ):
        raise ValueError("Nazwa profilu certyfikatu Azure Artifact Signing ma niepoprawny format.")
    if account.casefold().startswith("replace") or profile.casefold().startswith("replace"):
        raise ValueError("Zastąp placeholdery w kopii metadata rzeczywistą nazwą konta i profilu.")

    correlation = payload.get("CorrelationId")
    if correlation is not None:
        correlation_text = str(correlation)
        if not correlation_text or len(correlation_text) > 128 or any(char in correlation_text for char in "\r\n"):
            raise ValueError("CorrelationId Azure Artifact Signing musi mieć 1-128 znaków bez nowych linii.")
    excluded = payload.get("ExcludeCredentials", [])
    if not isinstance(excluded, list) or any(not isinstance(value, str) for value in excluded):
        raise ValueError("ExcludeCredentials Azure Artifact Signing musi być listą nazw mechanizmów logowania.")
    if len(excluded) != len(set(excluded)) or set(excluded) - ARTIFACT_SIGNING_CREDENTIAL_NAMES:
        raise ValueError("ExcludeCredentials Azure Artifact Signing zawiera duplikat lub nieznaną nazwę.")
    return payload


def normalized_options(options: AuthenticodeOptions) -> AuthenticodeOptions:
    mode = signing_mode(options)
    timestamp_url = options.timestamp_url.strip()
    if not timestamp_url:
        timestamp_url = (
            ARTIFACT_SIGNING_TIMESTAMP_URL if mode == "azure-artifact-signing" else DEFAULT_TIMESTAMP_URL
        )
    dlib_path = None
    metadata_path = None
    thumbprint = ""
    if mode == "certificate-store":
        thumbprint = normalize_thumbprint(options.thumbprint)
    else:
        dlib_path = find_artifact_signing_dlib(options.artifact_signing_dlib)
        metadata_path = options.artifact_signing_metadata.expanduser().resolve()
        validate_artifact_signing_metadata(metadata_path)
    return AuthenticodeOptions(
        thumbprint=thumbprint,
        signtool_path=find_signtool(options.signtool_path),
        timestamp_url=validate_timestamp_url(timestamp_url),
        artifact_signing_dlib=dlib_path,
        artifact_signing_metadata=metadata_path,
    )


def build_sign_command(options: AuthenticodeOptions, target: Path) -> list[str]:
    if options.signtool_path is None:
        raise ValueError("Brak rozwiązanej ścieżki SignTool.exe.")
    mode = signing_mode(options)
    command = [str(options.signtool_path), "sign"]
    if mode == "certificate-store":
        command.extend(["/s", "My", "/sha1", normalize_thumbprint(options.thumbprint)])
    else:
        if options.artifact_signing_dlib is None or options.artifact_signing_metadata is None:
            raise ValueError("Brak rozwiązanej konfiguracji Azure Artifact Signing.")
        validate_artifact_signing_metadata(options.artifact_signing_metadata)
        command.extend(
            [
                "/v",
                "/debug",
                "/dlib",
                str(options.artifact_signing_dlib),
                "/dmdf",
                str(options.artifact_signing_metadata),
            ]
        )
    command.extend(
        [
            "/fd",
            "SHA256",
            "/tr",
            validate_timestamp_url(options.timestamp_url),
            "/td",
            "SHA256",
            "/d",
            "Przerywnik",
            str(target.resolve()),
        ]
    )
    return command


def build_verify_command(options: AuthenticodeOptions, target: Path) -> list[str]:
    if options.signtool_path is None:
        raise ValueError("Brak rozwiązanej ścieżki SignTool.exe.")
    return build_verify_path_command(options.signtool_path, target)


def build_verify_path_command(signtool_path: Path, target: Path) -> list[str]:
    return [
        str(signtool_path),
        "verify",
        "/pa",
        "/all",
        "/tw",
        "/v",
        str(target.resolve()),
    ]


def _run_signtool(command: list[str], operation: str) -> None:
    result = subprocess.run(command, capture_output=True, text=True, shell=False)
    if result.returncode != 0:
        raise RuntimeError(
            f"SignTool nie wykonał operacji: {operation}.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )


def sign_authenticode(options: AuthenticodeOptions, target: Path) -> None:
    if not target.is_file():
        raise FileNotFoundError(f"Brak pliku do podpisania: {target}")
    _run_signtool(build_sign_command(options, target), "podpis")


def verify_authenticode(options: AuthenticodeOptions, target: Path) -> None:
    if not target.is_file():
        raise FileNotFoundError(f"Brak pliku do weryfikacji podpisu: {target}")
    _run_signtool(build_verify_command(options, target), "weryfikacja podpisu")


def verify_authenticode_path(signtool_path: Path, target: Path) -> None:
    tool = find_signtool(signtool_path)
    if not target.is_file():
        raise FileNotFoundError(f"Brak pliku do weryfikacji podpisu: {target}")
    _run_signtool(build_verify_path_command(tool, target), "weryfikacja podpisu")


def inno_sign_tool_argument(options: AuthenticodeOptions, name: str = "BreakKeeperAuthenticode") -> str:
    if options.signtool_path is None:
        raise ValueError("Brak rozwiązanej ścieżki SignTool.exe.")
    safe_name = str(name).strip()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", safe_name):
        raise ValueError("Nazwa narzędzia podpisu Inno Setup jest niepoprawna.")
    mode = signing_mode(options)
    timestamp_url = validate_timestamp_url(options.timestamp_url)
    signtool = str(options.signtool_path)
    if any(character in signtool for character in ('"', "$", "\r", "\n")):
        raise ValueError("Ścieżka SignTool zawiera znaki niedozwolone w definicji Inno Setup.")
    if mode == "certificate-store":
        thumbprint = normalize_thumbprint(options.thumbprint)
        command = (
            f"$q{signtool}$q sign /s My /sha1 {thumbprint} /fd SHA256 "
            f"/tr {timestamp_url} /td SHA256 /d $qPrzerywnik$q $f"
        )
    else:
        if options.artifact_signing_dlib is None or options.artifact_signing_metadata is None:
            raise ValueError("Brak rozwiązanej konfiguracji Azure Artifact Signing.")
        dlib = str(options.artifact_signing_dlib)
        metadata = str(options.artifact_signing_metadata)
        if any(character in dlib + metadata for character in ('"', "$", "\r", "\n")):
            raise ValueError("Ścieżka Azure Artifact Signing zawiera znaki niedozwolone w definicji Inno Setup.")
        command = (
            f"$q{signtool}$q sign /v /debug /dlib $q{dlib}$q /dmdf $q{metadata}$q "
            f"/fd SHA256 /tr {timestamp_url} /td SHA256 /d $qPrzerywnik$q $f"
        )
    return f"/S{safe_name}={command}"
