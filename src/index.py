"""
Executable runtime for the Cyber Interviewer skill.
"""

from __future__ import annotations

import argparse
import ast
import html
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import zipfile
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlparse
from urllib.request import Request, urlopen

from pypdf import PdfReader


ROOT = pathlib.Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / ".cache"
CHECKOUT_DIR = CACHE_DIR / "checkouts"
IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
}
PYTHON_SUFFIXES = {".py"}
CPP_SUFFIXES = {".cpp", ".cc", ".cxx", ".c", ".hpp", ".h", ".hh", ".hxx"}
SPECIAL_FILES = {
    "readme.md",
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
    "cmakelists.txt",
    "makefile",
}
RESUME_FILENAME_RE = re.compile(r"(resume|cv|curriculum|简历)", re.IGNORECASE)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(\+?\d[\d\s().-]{7,}\d)")
METRIC_RE = re.compile(r"(\d+%|\d+\+|\$\d+|\d+\s*(ms|s|req|users|qps|GB|MB|TB))", re.IGNORECASE)
CN_INTERVIEW_DOMAINS = [
    "nowcoder.com",
    "1point3acres.com",
    "leetcode.cn",
    "zhihu.com",
    "bosszhipin.com",
]
GLOBAL_INTERVIEW_DOMAINS = [
    "glassdoor.com",
    "indeed.com",
    "teamblind.com",
]
ALGORITHM_POSITIVE_ROLE_KEYWORDS = {
    "software engineer",
    "software developer",
    "backend",
    "frontend",
    "full stack",
    "fullstack",
    "sde",
    "developer",
    "engineer",
    "ml",
    "machine learning",
    "ai",
    "quant",
    "trading",
    "c++",
    "cpp",
    "算法",
    "开发",
    "工程师",
    "后端",
    "前端",
}
ALGORITHM_NEGATIVE_ROLE_KEYWORDS = {
    "product manager",
    "designer",
    "qa",
    "test engineer",
    "security analyst",
    "analyst",
    "sales",
    "运营",
    "产品经理",
    "设计师",
}


def _dedupe(items: Iterable[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _line_span(start: Optional[int], end: Optional[int]) -> str:
    if start and end and end > start:
        return f"lines {start}-{end}"
    if start:
        return f"line {start}"
    return "unknown line"


def _first_non_empty(items: Iterable[str], fallback: str) -> str:
    for item in items:
        candidate = str(item).strip()
        if candidate:
            return candidate
    return fallback


def _normalize_string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        candidate = value.strip()
        return [candidate] if candidate else []
    if isinstance(value, Iterable):
        result: List[str] = []
        for item in value:
            candidate = str(item).strip()
            if candidate:
                result.append(candidate)
        return result
    candidate = str(value).strip()
    return [candidate] if candidate else []


def _fetch_json(url: str) -> Any:
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "cyber-interviewer-skill/0.2.0",
        },
    )
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def _fetch_text(url: str) -> str:
    request = Request(url, headers={"User-Agent": "cyber-interviewer-skill/0.2.0"})
    with urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", errors="replace")


def _run_command(args: List[str], cwd: Optional[pathlib.Path] = None) -> Tuple[int, str, str]:
    completed = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return completed.returncode, completed.stdout, completed.stderr


def auto_find_resume() -> Optional[str]:
    home = pathlib.Path.home()
    candidates: List[pathlib.Path] = []
    for root in [home / "Desktop", home / "Documents", home / "Downloads"]:
        if not root.exists():
            continue
        for path in root.rglob("*.pdf"):
            if path.is_dir():
                continue
            try:
                depth = len(path.relative_to(root).parts)
            except ValueError:
                depth = 99
            if depth > 3:
                continue
            if RESUME_FILENAME_RE.search(path.name):
                candidates.append(path)
    if not candidates:
        return None
    candidates.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    return candidates[0].as_posix()


def _discover_github_repos_from_html(
    username: str,
    repo_limit: int,
    repo_names: Optional[List[str]] = None,
) -> List[str]:
    selected_names = {name.lower() for name in (repo_names or [])}
    html_text = _fetch_text(f"https://github.com/{quote(username)}?tab=repositories")
    pattern = re.compile(
        rf'href="/{re.escape(username)}/([^"/?#]+)"\s+itemprop="name codeRepository"',
        re.IGNORECASE,
    )
    repo_urls: List[str] = []
    for match in pattern.finditer(html_text):
        repo_name = match.group(1).strip()
        if selected_names and repo_name.lower() not in selected_names:
            continue
        repo_urls.append(f"https://github.com/{username}/{repo_name}")
        if len(repo_urls) >= repo_limit:
            break
    return _dedupe(repo_urls)


def _discover_github_repos(
    username: str,
    repo_limit: int,
    repo_names: Optional[List[str]] = None,
    include_forks: bool = False,
) -> List[str]:
    repo_limit = max(1, min(repo_limit, 20))
    selected_names = {name.lower() for name in (repo_names or [])}
    api_url = (
        "https://api.github.com/users/"
        f"{quote(username)}/repos?sort=updated&per_page=100&type=owner"
    )
    try:
        payload = _fetch_json(api_url)
        if not isinstance(payload, list):
            raise ValueError(f"failed to load repositories for github user '{username}'")
        repo_urls: List[str] = []
        for repo in payload:
            if not isinstance(repo, dict):
                continue
            if repo.get("fork") and not include_forks:
                continue
            html_url = str(repo.get("html_url", "")).strip()
            repo_name = str(repo.get("name", "")).strip().lower()
            if selected_names and repo_name not in selected_names:
                continue
            if html_url:
                repo_urls.append(html_url)
            if len(repo_urls) >= repo_limit:
                break
        return repo_urls
    except (HTTPError, URLError, ValueError):
        return _discover_github_repos_from_html(username, repo_limit, repo_names)


def parse_repo_url(repo_url: str) -> Tuple[str, str]:
    parsed = urlparse(repo_url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        raise ValueError(f"unsupported repo url: {repo_url}")
    return parts[0], parts[1].removesuffix(".git")


def build_task_brief() -> Dict[str, Any]:
    return {
        "goals": [
            "Extract and review resume claims",
            "Inspect repository architecture and code quality",
            "Cross-examine the candidate on exact code paths and tradeoffs",
            "Search recent interview signals for the target role",
            "Add algorithm pressure when the target role is likely to include coding rounds",
            "Generate a personalized avoidance guide",
            "Run a tough but fair mock interview",
        ],
        "required_outputs": [
            "candidate_snapshot",
            "resume_review",
            "project_deep_dive",
            "current_interview_signals",
            "algorithm_pressure_plan",
            "avoidance_guide",
            "interview_protocol",
            "mock_interview_plan",
            "question_ladder",
            "first_question",
            "final_analysis_report_after_interview",
        ],
    }


def preferred_interview_domains(language: str, target_company: Optional[str]) -> List[str]:
    domains = list(CN_INTERVIEW_DOMAINS if language.lower().startswith("zh") else GLOBAL_INTERVIEW_DOMAINS)
    if target_company and target_company.lower() in {"bytedance", "字节", "字节跳动"}:
        domains = _dedupe(["nowcoder.com", "1point3acres.com", "zhihu.com"] + domains)
    return domains


def build_site_constrained_queries(
    target_role: str,
    target_company: Optional[str],
    language: str,
) -> List[str]:
    domains = preferred_interview_domains(language, target_company)
    company_term = target_company.strip() if target_company else ""
    role_term = target_role.strip()
    zh_role = "后端开发" if "backend" in role_term.lower() else role_term

    queries: List[str] = []
    for domain in domains[:4]:
        if language.lower().startswith("zh"):
            if company_term:
                queries.append(f"site:{domain} {company_term} {zh_role} 面经")
                queries.append(f"site:{domain} {company_term} {zh_role} 面试")
            else:
                queries.append(f"site:{domain} {zh_role} 面经")
        else:
            if company_term:
                queries.append(f"site:{domain} {company_term} {role_term} interview experience")
                queries.append(f"site:{domain} {company_term} {role_term} interview process")
            else:
                queries.append(f"site:{domain} {role_term} interview experience")
    return _dedupe(queries)


def normalize_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")

    discovery_notes: List[str] = []
    resume_path = str(payload.get("resume_path", "")).strip()
    auto_resume = bool(payload.get("auto_find_resume", True))
    if not resume_path and auto_resume:
        discovered_resume = auto_find_resume()
        if discovered_resume:
            resume_path = discovered_resume
            discovery_notes.append(f"Auto-discovered resume PDF at '{resume_path}'.")

    github_username = str(payload.get("github_username", "")).strip()
    repo_limit_raw = payload.get("repo_limit", 5)
    repo_limit = int(repo_limit_raw) if str(repo_limit_raw).strip() else 5
    repo_names = _normalize_string_list(payload.get("repo_names"))
    include_forks = bool(payload.get("include_forks", False))
    repo_urls = _dedupe(
        _normalize_string_list(payload.get("repo_urls"))
        + _normalize_string_list(payload.get("repo_url"))
    )
    local_repo_paths = _dedupe(
        _normalize_string_list(payload.get("local_repo_paths"))
        + _normalize_string_list(payload.get("local_repo_path"))
    )
    target_role = str(payload.get("target_role", "")).strip() or "software engineer"
    target_company = str(payload.get("target_company", "")).strip()
    language = str(payload.get("language", "")).strip() or "auto"
    mode = str(payload.get("mode", "")).strip() or "both"
    output_format = str(payload.get("output_format", "")).strip() or "json"
    dry_run = bool(payload.get("dry_run", False))

    if github_username and not repo_urls and not local_repo_paths:
        repo_urls = _discover_github_repos(
            github_username,
            repo_limit,
            repo_names,
            include_forks,
        )
        if repo_urls:
            discovery_notes.append(
                f"Discovered {len(repo_urls)} public GitHub repositories from username '{github_username}'."
            )
        else:
            discovery_notes.append(
                f"No matching public GitHub repositories were discovered for username '{github_username}'."
            )

    if not resume_path and not repo_urls and not local_repo_paths and not github_username:
        raise ValueError(
            "provide at least one of resume_path, github_username, repo_urls/repo_url, or local_repo_paths/local_repo_path"
        )
    if mode not in {"report", "interactive", "both"}:
        raise ValueError("mode must be one of: report, interactive, both")
    if output_format not in {"json", "markdown"}:
        raise ValueError("output_format must be one of: json, markdown")

    search_queries = build_site_constrained_queries(
        target_role=target_role,
        target_company=target_company or None,
        language=language,
    )
    search_domains = preferred_interview_domains(language, target_company or None)

    return {
        "resume_path": resume_path or None,
        "auto_find_resume": auto_resume,
        "github_username": github_username or None,
        "repo_limit": repo_limit,
        "repo_names": repo_names,
        "include_forks": include_forks,
        "repo_urls": repo_urls,
        "repo_url": repo_urls[0] if repo_urls else None,
        "local_repo_paths": local_repo_paths,
        "local_repo_path": local_repo_paths[0] if local_repo_paths else None,
        "target_role": target_role,
        "target_company": target_company or None,
        "language": language,
        "mode": mode,
        "output_format": output_format,
        "dry_run": dry_run,
        "search_queries": search_queries,
        "search_domains": search_domains,
        "discovery_notes": discovery_notes,
    }


def extract_resume_text(resume_path: Optional[str]) -> Dict[str, Any]:
    if not resume_path:
        return {"path": None, "text": "", "pages": 0, "status": "missing", "warnings": ["No resume PDF was provided or discovered."]}
    path = pathlib.Path(resume_path)
    if not path.exists():
        return {"path": resume_path, "text": "", "pages": 0, "status": "missing", "warnings": [f"Resume path does not exist: {resume_path}"]}
    try:
        reader = PdfReader(str(path))
        texts = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n".join(part for part in texts if part)
        warnings: List[str] = []
        if not text.strip():
            warnings.append("PDF text extraction returned almost no text. The file may be image-based.")
        return {"path": path.as_posix(), "text": text, "pages": len(reader.pages), "status": "ok" if text.strip() else "weak", "warnings": warnings}
    except Exception as exc:  # noqa: BLE001
        return {"path": path.as_posix(), "text": "", "pages": 0, "status": "error", "warnings": [f"Failed to extract PDF text: {exc}"]}


def analyze_resume(extracted: Dict[str, Any]) -> Dict[str, Any]:
    text = extracted.get("text", "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = ""
    for line in lines[:8]:
        if len(line) < 60 and "@" not in line and not PHONE_RE.search(line):
            name = line
            break

    email_match = EMAIL_RE.search(text)
    phone_match = PHONE_RE.search(text)
    project_lines = [line for line in lines if re.search(r"(project|项目)", line, re.IGNORECASE)]
    skill_lines = [line for line in lines if re.search(r"(skill|stack|技术|python|c\+\+|cpp|java|go|react|sql)", line, re.IGNORECASE)]
    metric_count = len(METRIC_RE.findall(text))
    strengths: List[str] = []
    risks: List[str] = []
    if email_match:
        strengths.append("Resume includes direct contact information.")
    else:
        risks.append("Resume text does not clearly expose an email address.")
    if metric_count >= 2:
        strengths.append("Resume includes measurable impact claims.")
    else:
        risks.append("Project bullets appear light on metrics and concrete outcomes.")
    if project_lines:
        strengths.append(f"Resume mentions {len(project_lines)} project-oriented lines that can anchor interview stories.")
    else:
        risks.append("Resume text extraction did not surface clear project sections.")
    if extracted.get("status") != "ok":
        risks.extend(extracted.get("warnings", []))

    return {
        "name": name or "Unknown Candidate",
        "email": email_match.group(0) if email_match else None,
        "phone": phone_match.group(0) if phone_match else None,
        "project_lines": project_lines[:10],
        "skill_lines": skill_lines[:8],
        "metric_count": metric_count,
        "excerpt": " ".join(lines[:6])[:320],
        "strengths": strengths,
        "risks": risks,
        "warnings": extracted.get("warnings", []),
    }


def ensure_repo_checkout(repo_url: str) -> Dict[str, Any]:
    owner, repo = parse_repo_url(repo_url)
    CHECKOUT_DIR.mkdir(parents=True, exist_ok=True)
    target_dir = CHECKOUT_DIR / f"{owner}__{repo}"
    if target_dir.exists():
        return {
            "repo_url": repo_url,
            "local_path": target_dir.as_posix(),
            "status": "cached",
            "note": "Using existing cached checkout.",
        }
    code, _, stderr = _run_command(["git", "clone", "--depth", "1", repo_url, str(target_dir)])
    if code == 0:
        return {
            "repo_url": repo_url,
            "local_path": target_dir.as_posix(),
            "status": "cloned",
            "note": "Repository cloned successfully.",
        }
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    archive_note = _download_repo_archive(repo_url, target_dir)
    if archive_note:
        return {
            "repo_url": repo_url,
            "local_path": target_dir.as_posix(),
            "status": "downloaded",
            "note": archive_note,
        }
    if code != 0:
        return {
            "repo_url": repo_url,
            "local_path": None,
            "status": "error",
            "note": (stderr.strip() or "git clone failed") + " | Archive fallback also failed.",
        }
    return {"repo_url": repo_url, "local_path": None, "status": "error", "note": "Repository download failed."}


def _download_repo_archive(repo_url: str, target_dir: pathlib.Path) -> Optional[str]:
    owner, repo = parse_repo_url(repo_url)
    temp_root = target_dir.parent / f"{target_dir.name}__tmp"
    if temp_root.exists():
        shutil.rmtree(temp_root, ignore_errors=True)
    temp_root.mkdir(parents=True, exist_ok=True)
    try:
        for branch in ("main", "master"):
            archive_url = f"https://github.com/{owner}/{repo}/archive/refs/heads/{branch}.zip"
            try:
                data = urlopen(Request(archive_url, headers={"User-Agent": "cyber-interviewer-skill/0.2.0"}), timeout=25).read()
            except Exception:  # noqa: BLE001
                continue
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                archive.extractall(temp_root)
            extracted_dirs = [item for item in temp_root.iterdir() if item.is_dir()]
            if not extracted_dirs:
                continue
            extracted_dir = extracted_dirs[0]
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            shutil.move(str(extracted_dir), str(target_dir))
            return f"Repository downloaded from GitHub archive ({branch}.zip fallback)."
    finally:
        if temp_root.exists():
            shutil.rmtree(temp_root, ignore_errors=True)
    return None


def _summarize_python_file(path: pathlib.Path) -> Dict[str, Any]:
    source = path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(source)
    imports: List[str] = []
    classes: List[str] = []
    functions: List[str] = []
    strengths: List[str] = []
    risks: List[str] = []
    focus_points: List[Dict[str, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.append(node.module)
        elif isinstance(node, ast.ClassDef):
            classes.append(node.name)
        elif isinstance(node, ast.FunctionDef):
            functions.append(node.name)
            if len(node.args.args) >= 2 and node.returns is not None:
                strengths.append(f"Function '{node.name}' exposes explicit return typing.")
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None or (isinstance(node.type, ast.Name) and node.type.id == "Exception"):
                risks.append("Broad exception handling appears in core logic.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                risks.append(f"Dynamic execution via '{node.func.id}' appears in the file.")
            if isinstance(node.func, ast.Attribute) and node.func.attr == "run":
                for keyword in node.keywords:
                    if keyword.arg == "shell" and getattr(keyword.value, "value", None) is True:
                        risks.append("subprocess.run(..., shell=True) appears in the file.")

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name_lower = node.name.lower()
            reasons: List[str] = []
            if name_lower in {"main", "run", "serve", "handle", "process", "predict", "train", "infer"}:
                reasons.append("likely orchestration or execution entry")
            if len(node.body) >= 12:
                reasons.append("large function that an interviewer can dissect step by step")
            if any(isinstance(child, ast.Try) for child in ast.walk(node)):
                reasons.append("owns error-handling behavior")
            focus_points.append(
                {
                    "symbol": node.name,
                    "kind": "function",
                    "line_span": _line_span(getattr(node, "lineno", None), getattr(node, "end_lineno", None)),
                    "reason": _first_non_empty(reasons, "part of the core control flow"),
                }
            )
        elif isinstance(node, ast.ClassDef):
            methods = [item.name for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
            reasons = []
            if methods:
                reasons.append(f"coordinates behavior through methods such as {', '.join(methods[:3])}")
            if len(methods) >= 4:
                reasons.append("large stateful surface that needs a clean ownership story")
            focus_points.append(
                {
                    "symbol": node.name,
                    "kind": "class",
                    "line_span": _line_span(getattr(node, "lineno", None), getattr(node, "end_lineno", None)),
                    "reason": _first_non_empty(reasons, "important object boundary in the module"),
                }
            )

    if "__main__" in source:
        strengths.append("File contains a direct CLI or script entry point.")
    if len(source.splitlines()) > 500:
        risks.append("This Python file is quite large and may be hard to defend without a strong module story.")

    parts: List[str] = []
    if classes:
        parts.append(f"Defines classes: {', '.join(classes[:4])}.")
    if functions:
        parts.append(f"Key functions include: {', '.join(functions[:6])}.")
    if imports:
        parts.append(f"Imports suggest dependencies on: {', '.join(_dedupe(imports)[:6])}.")

    return {
        "path": path.as_posix(),
        "language": "Python",
        "summary": " ".join(parts) or "Python module detected.",
        "strengths": _dedupe(strengths)[:4],
        "risks": _dedupe(risks)[:4],
        "focus_points": focus_points[:4],
    }


def _summarize_cpp_file(path: pathlib.Path) -> Dict[str, Any]:
    source = path.read_text(encoding="utf-8", errors="replace")
    classes = re.findall(r"\b(class|struct)\s+([A-Za-z_]\w*)", source)
    includes = re.findall(r'#include\s+[<"]([^>"]+)[>"]', source)
    strengths: List[str] = []
    risks: List[str] = []
    focus_points: List[Dict[str, str]] = []

    if re.search(r"\bmain\s*\(", source):
        strengths.append("File appears to participate in the executable entry path.")
    if "std::thread" in source:
        strengths.append("Concurrency primitives appear in the implementation.")
    if re.search(r"\bnew\b", source) or re.search(r"\bdelete\b", source):
        risks.append("Raw heap management appears; be ready to justify ownership and lifetime choices.")
    if "using namespace std;" in source:
        risks.append("Uses 'using namespace std;', which interviewers often challenge in production C++ code.")
    if "TODO" in source or "FIXME" in source:
        risks.append("Contains TODO or FIXME markers in visible implementation paths.")
    if len(source.splitlines()) > 600:
        risks.append("Large C/C++ translation unit may indicate weak separation of concerns.")

    for class_name in [item[1] for item in classes[:3]]:
        class_match = re.search(rf"\b(class|struct)\s+{re.escape(class_name)}\b", source)
        focus_points.append(
            {
                "symbol": class_name,
                "kind": "class",
                "line_span": _line_span(source.count("\n", 0, class_match.start()) + 1 if class_match else None, None),
                "reason": "stateful or type boundary worth defending in detail",
            }
        )
    function_pattern = re.compile(
        r"^[\t ]*(?:template\s*<[^>]+>\s*)?(?:[\w:&*<>\[\],~]+\s+)+([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?\{",
        re.MULTILINE,
    )
    for match in function_pattern.finditer(source):
        function_name = match.group(1)
        if function_name in {"if", "for", "while", "switch", "catch"}:
            continue
        reasons: List[str] = []
        lowered = function_name.lower()
        if lowered in {"main", "run", "handle", "process", "solve", "update"}:
            reasons.append("likely execution or orchestration path")
        focus_points.append(
            {
                "symbol": function_name,
                "kind": "function",
                "line_span": _line_span(source.count("\n", 0, match.start()) + 1, None),
                "reason": _first_non_empty(reasons, "core implementation surface worth tracing line by line"),
            }
        )
        if len(focus_points) >= 4:
            break

    class_names = [item[1] for item in classes[:4]]
    parts: List[str] = []
    if class_names:
        parts.append(f"Defines types such as {', '.join(class_names)}.")
    if includes:
        parts.append(f"Includes: {', '.join(_dedupe(includes)[:6])}.")

    return {
        "path": path.as_posix(),
        "language": "C/C++",
        "summary": " ".join(parts) or "C/C++ source detected.",
        "strengths": _dedupe(strengths)[:4],
        "risks": _dedupe(risks)[:4],
        "focus_points": _dedupe_focus_points(focus_points)[:4],
    }


def _dedupe_focus_points(points: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    result: List[Dict[str, str]] = []
    for point in points:
        key = (point.get("symbol"), point.get("line_span"))
        if key in seen:
            continue
        seen.add(key)
        result.append(point)
    return result


def _score_candidate_file(path: pathlib.Path) -> int:
    name = path.name.lower()
    score = 0
    if name in {"main.py", "app.py", "server.py", "cli.py", "__main__.py", "main.cpp", "main.cc"}:
        score += 8
    if any(token in name for token in ["main", "app", "server", "train", "infer", "dashboard", "route", "service"]):
        score += 4
    if path.suffix.lower() in PYTHON_SUFFIXES | CPP_SUFFIXES:
        score += 3
    try:
        score += min(int(path.stat().st_size / 5000), 6)
    except OSError:
        pass
    return score


def build_repo_pressure_points(repo_name: str, key_files: List[Dict[str, Any]], risks: List[str]) -> List[str]:
    prompts: List[str] = []
    for key_file in key_files[:3]:
        filename = pathlib.Path(key_file["path"]).name
        for focus in key_file.get("focus_points", [])[:2]:
            prompts.append(
                f"In {repo_name}/{filename}, walk me through {focus['symbol']} ({focus['line_span']}). "
                f"Why does it own this responsibility, what inputs does it trust, and where does it fail first?"
            )
        for risk in key_file.get("risks", [])[:1]:
            prompts.append(
                f"In {repo_name}/{filename}, show me the exact code path behind this concern and defend it under pressure: {risk}"
            )
    for risk in risks[:2]:
        prompts.append(f"Point to the exact file and decision in {repo_name} that best answers this concern: {risk}")
    return _dedupe(prompts)


def build_repo_questions(repo_name: str, key_files: List[Dict[str, Any]], risks: List[str]) -> List[str]:
    questions = [
        f"Skip the sales pitch. Explain exactly what problem {repo_name} solves, what you personally owned, and what would break if your code were removed.",
    ]
    questions.extend(build_repo_pressure_points(repo_name, key_files, risks)[:4])
    for risk in risks[:3]:
        questions.append(f"Defend this engineering choice in {repo_name} with code evidence, not intention: {risk}")
    questions.append(f"If I gave you one week before the interview to harden {repo_name}, what would you change first, how would you test it, and what tradeoff did you previously accept?")
    return _dedupe(questions)


def analyze_repo(local_path: str, source_label: str, source_url: Optional[str] = None) -> Dict[str, Any]:
    repo_root = pathlib.Path(local_path)
    if not repo_root.exists():
        return {
            "name": pathlib.Path(local_path).name,
            "source": source_label,
            "source_url": source_url,
            "status": "error",
            "summary": "Repository path could not be found.",
            "strengths": [],
            "risks": [f"Missing local path: {local_path}"],
            "key_files": [],
            "interview_questions": [],
        }

    all_files: List[pathlib.Path] = []
    readme_present = False
    tests_present = False
    ci_present = False
    language_counts = {"python": 0, "cpp": 0}

    for current_root, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [name for name in dirnames if name not in IGNORE_DIRS]
        current_path = pathlib.Path(current_root)
        rel_root = current_path.relative_to(repo_root).as_posix().lower()
        if rel_root.startswith("tests") or "/tests" in rel_root:
            tests_present = True
        for filename in filenames:
            path = current_path / filename
            all_files.append(path)
            lower_name = filename.lower()
            if lower_name.startswith("readme"):
                readme_present = True
            if ".github/workflows" in path.as_posix().lower():
                ci_present = True
            if path.suffix.lower() in PYTHON_SUFFIXES:
                language_counts["python"] += 1
            elif path.suffix.lower() in CPP_SUFFIXES:
                language_counts["cpp"] += 1

    candidate_files = [path for path in all_files if path.suffix.lower() in PYTHON_SUFFIXES | CPP_SUFFIXES or path.name.lower() in SPECIAL_FILES]
    candidate_files.sort(key=_score_candidate_file, reverse=True)

    key_files: List[Dict[str, Any]] = []
    aggregate_strengths: List[str] = []
    aggregate_risks: List[str] = []
    for path in candidate_files[:6]:
        if path.suffix.lower() in PYTHON_SUFFIXES:
            try:
                summary = _summarize_python_file(path)
            except Exception as exc:  # noqa: BLE001
                summary = {"path": path.as_posix(), "language": "Python", "summary": "Python file found but parsing failed.", "strengths": [], "risks": [f"AST parsing failed: {exc}"]}
        elif path.suffix.lower() in CPP_SUFFIXES:
            summary = _summarize_cpp_file(path)
        else:
            continue
        key_files.append(summary)
        aggregate_strengths.extend(summary["strengths"])
        aggregate_risks.extend(summary["risks"])

    if readme_present:
        aggregate_strengths.append("Repository includes top-level documentation.")
    else:
        aggregate_risks.append("Repository lacks an obvious README, making project storytelling harder.")
    if tests_present:
        aggregate_strengths.append("Repository includes tests or a dedicated tests directory.")
    else:
        aggregate_risks.append("No obvious tests directory was detected.")
    if ci_present:
        aggregate_strengths.append("Repository includes CI workflow signals.")

    dominant: List[str] = []
    if language_counts["python"]:
        dominant.append(f"Python ({language_counts['python']} files)")
    if language_counts["cpp"]:
        dominant.append(f"C/C++ ({language_counts['cpp']} files)")
    if not dominant:
        dominant.append("mixed or non-code-heavy repository")

    key_paths = [pathlib.Path(item["path"]).name for item in key_files[:3]]
    code_pressure_points = build_repo_pressure_points(repo_root.name, key_files, aggregate_risks)[:6]
    return {
        "name": repo_root.name,
        "source": source_label,
        "source_url": source_url,
        "status": "ok",
        "summary": f"Likely main code surfaces are {', '.join(key_paths)}. Dominant stack: {', '.join(dominant)}.",
        "dominant_languages": dominant,
        "strengths": _dedupe(aggregate_strengths)[:6],
        "risks": _dedupe(aggregate_risks)[:6],
        "key_files": key_files,
        "code_pressure_points": code_pressure_points,
        "interview_questions": build_repo_questions(repo_root.name, key_files, aggregate_risks)[:6],
    }


def collect_repo_analyses(normalized: Dict[str, Any]) -> Dict[str, Any]:
    repo_results: List[Dict[str, Any]] = []
    checkout_notes: List[str] = []
    for repo_url in normalized["repo_urls"]:
        checkout = ensure_repo_checkout(repo_url)
        checkout_notes.append(f"{repo_url}: {checkout['note']}")
        if checkout["local_path"]:
            repo_results.append(analyze_repo(checkout["local_path"], "github", repo_url))
        else:
            repo_results.append(
                {
                    "name": repo_url.rstrip("/").split("/")[-1],
                    "source": "github",
                    "source_url": repo_url,
                    "status": "error",
                    "summary": "Repository checkout failed.",
                    "strengths": [],
                    "risks": [checkout["note"]],
                    "key_files": [],
                    "interview_questions": [],
                }
            )
    for local_repo_path in normalized["local_repo_paths"]:
        repo_results.append(analyze_repo(local_repo_path, "local", None))
    return {"repositories": repo_results, "checkout_notes": checkout_notes}


def search_duckduckgo(query: str, limit: int = 3) -> List[Dict[str, str]]:
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    try:
        html_text = _fetch_text(url)
    except Exception as exc:  # noqa: BLE001
        return [{"title": f"Search failed for query: {query}", "url": "", "snippet": str(exc)}]

    results: List[Dict[str, str]] = []
    pattern = re.compile(
        r'<a rel="nofollow" class="result__a" href="(?P<url>[^"]+)">(?P<title>.*?)</a>.*?<a class="result__snippet".*?>(?P<snippet>.*?)</a>',
        re.DOTALL,
    )
    for match in pattern.finditer(html_text):
        results.append(
            {
                "title": html.unescape(re.sub(r"<.*?>", "", match.group("title"))).strip(),
                "url": html.unescape(match.group("url")).strip(),
                "snippet": html.unescape(re.sub(r"<.*?>", "", match.group("snippet"))).strip(),
            }
        )
        if len(results) >= limit:
            break
    if not results:
        results.append(
            {
                "title": f"No parsed results for query: {query}",
                "url": "",
                "snippet": "The search provider returned no easily parsed results.",
            }
        )
    return results


def _normalize_result_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//duckduckgo.com/l/?"):
        parsed = urlparse("https:" + url)
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return url


def _result_matches_company(item: Dict[str, Any], target_company: Optional[str]) -> bool:
    if not target_company:
        return True
    haystack = " ".join(
        [
            str(item.get("title", "")),
            str(item.get("snippet", "")),
            str(item.get("url", "")),
            str(item.get("query", "")),
        ]
    ).lower()
    return target_company.lower() in haystack


def _result_matches_domain(item: Dict[str, Any], allowed_domains: List[str]) -> bool:
    if not allowed_domains:
        return True
    url = item.get("url", "")
    if not url:
        return False
    host = urlparse(url).netloc.lower()
    return any(domain in host for domain in allowed_domains)


def extract_signal_themes(interview_signals: List[Dict[str, Any]]) -> List[str]:
    themes: List[str] = []
    for item in interview_signals:
        haystack = " ".join([item.get("title", ""), item.get("snippet", "")]).lower()
        if "system design" in haystack:
            themes.append("system design")
        if "behavior" in haystack or "behavioral" in haystack:
            themes.append("behavioral")
        if "coding" in haystack or "leetcode" in haystack:
            themes.append("coding")
        if "project" in haystack:
            themes.append("project deep dive")
        if "distributed" in haystack or "backend" in haystack:
            themes.append("backend architecture")
    return _dedupe(themes)


def role_needs_algorithms(target_role: str, interview_signals: List[Dict[str, Any]]) -> bool:
    lowered = target_role.lower()
    if any(keyword in lowered for keyword in ALGORITHM_NEGATIVE_ROLE_KEYWORDS):
        return False
    if any(keyword in lowered for keyword in ALGORITHM_POSITIVE_ROLE_KEYWORDS):
        return True
    themes = extract_signal_themes(interview_signals)
    return "coding" in themes


def choose_algorithm_focus_areas(target_role: str) -> List[str]:
    lowered = target_role.lower()
    if any(keyword in lowered for keyword in {"backend", "后端", "server", "distributed"}):
        return ["hashing and lookup design", "heap / top-k", "sliding window", "graph or BFS for dependency flow"]
    if any(keyword in lowered for keyword in {"ml", "machine learning", "ai", "算法"}):
        return ["heap / top-k retrieval", "graph traversal", "dynamic programming", "streaming data structures"]
    if any(keyword in lowered for keyword in {"quant", "trading", "c++", "cpp"}):
        return ["ordered maps / heaps", "sliding window", "binary search on answer", "latency-aware data structure choices"]
    if any(keyword in lowered for keyword in {"frontend", "前端", "client"}):
        return ["tree / graph traversal", "string parsing", "LRU / cache design", "event scheduling"]
    return ["hash map fundamentals", "tree / graph traversal", "heap / top-k", "dynamic programming"]


def _preferred_algorithm_language(repo_results: List[Dict[str, Any]]) -> str:
    language_haystack = " ".join(
        " ".join(repo.get("dominant_languages", []))
        for repo in repo_results
        if isinstance(repo, dict)
    ).lower()
    if "c/c++" in language_haystack or "c++" in language_haystack:
        return "C++"
    if "python" in language_haystack:
        return "Python"
    return "your strongest language"


def build_algorithm_plan(
    normalized: Dict[str, Any],
    repo_results: List[Dict[str, Any]],
    interview_signals: List[Dict[str, Any]],
) -> Dict[str, Any]:
    enabled = role_needs_algorithms(normalized["target_role"], interview_signals)
    focus_areas = choose_algorithm_focus_areas(normalized["target_role"]) if enabled else []
    implementation_language = _preferred_algorithm_language(repo_results)
    questions: List[str] = []
    role = normalized["target_role"]
    lowered = role.lower()
    if enabled:
        if any(keyword in lowered for keyword in {"backend", "后端", "server", "distributed"}):
            questions = [
                f"Code in {implementation_language}: given a stream of API events, return the top-k users in the last 10 minutes. Defend the data structure, update cost, and eviction logic.",
                f"Code in {implementation_language}: implement a rate limiter that supports burst traffic and explain what changes when the interviewer's follow-up increases traffic by 10x.",
            ]
        elif any(keyword in lowered for keyword in {"ml", "machine learning", "ai", "算法"}):
            questions = [
                f"Code in {implementation_language}: given a very large stream of scored candidates, keep the top-k items under tight memory constraints. Explain why your structure beats full sorting.",
                f"Code in {implementation_language}: solve a dependency-order problem on a graph and explain how you detect invalid input or cycles without hand-waving.",
            ]
        elif any(keyword in lowered for keyword in {"quant", "trading", "c++", "cpp"}):
            questions = [
                f"Code in {implementation_language}: maintain an order book with insert, cancel, and best bid/ask queries. Defend your time complexity under low-latency pressure.",
                f"Code in {implementation_language}: compute a rolling risk metric over a sliding time window and explain how you avoid hidden O(n^2) behavior.",
            ]
        else:
            questions = [
                f"Code in {implementation_language}: solve a graph or tree traversal problem and narrate your invariants before you type.",
                f"Code in {implementation_language}: implement top-k frequent elements and explain the time-space tradeoff between heap, bucket, and full sort solutions.",
            ]
    return {
        "enabled": enabled,
        "reason": (
            f"Algorithm pressure is enabled because '{normalized['target_role']}' usually receives coding rounds or recent signals mention coding."
            if enabled
            else f"Algorithm pressure is not emphasized for '{normalized['target_role']}' based on the available role signal."
        ),
        "focus_areas": focus_areas,
        "implementation_language": implementation_language,
        "challenge_questions": questions[:2],
    }


def search_interview_signals(normalized: Dict[str, Any]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    query_limit = 4 if normalized.get("target_company") else 2
    for query in normalized["search_queries"][:query_limit]:
        for result in search_duckduckgo(query, limit=3):
            normalized_url = _normalize_result_url(result["url"])
            findings.append(
                {
                    "query": query,
                    "title": result["title"],
                    "url": normalized_url,
                    "snippet": result["snippet"],
                    "searched_on": date.today().isoformat(),
                }
            )
    deduped: List[Dict[str, Any]] = []
    seen = set()
    for item in findings:
        key = (item["title"], item["url"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    domain_filtered = [item for item in deduped if _result_matches_domain(item, normalized.get("search_domains", []))]
    working_set = domain_filtered or deduped
    if normalized.get("target_company"):
        company_specific = [item for item in working_set if _result_matches_company(item, normalized["target_company"])]
        if company_specific:
            company_specific.extend([item for item in working_set if item not in company_specific][:2])
            return company_specific[:6]
    return working_set[:6]


def build_avoidance_guide(resume: Dict[str, Any], repo_results: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    guide: List[Dict[str, str]] = []
    for risk in resume["risks"][:2]:
        guide.append(
            {
                "trigger": "Tell me the impact of this project.",
                "risk": risk,
                "repair": "Answer with concrete ownership, scale, and one measurable outcome.",
                "proof": "Use a metric, benchmark, or explicit implementation detail from your repo.",
            }
        )
    for repo in repo_results[:2]:
        for risk in repo["risks"][:2]:
            proof = ", ".join(pathlib.Path(item["path"]).name for item in repo["key_files"][:2]) or "core modules"
            guide.append(
                {
                    "trigger": f"Why did you design {repo['name']} this way?",
                    "risk": risk,
                    "repair": "Explain the tradeoff, what alternatives you considered, and what you would improve next.",
                    "proof": f"Point to files like {proof}.",
                }
            )
    return guide[:6]


def build_interview_protocol(
    normalized: Dict[str, Any],
    repo_results: List[Dict[str, Any]],
    interview_signals: List[Dict[str, Any]],
) -> Dict[str, Any]:
    themes = extract_signal_themes(interview_signals)
    algorithm_plan = build_algorithm_plan(normalized, repo_results, interview_signals)
    focus_areas = [
        "ownership and scope",
        "architecture and control flow",
        "tradeoffs and alternatives",
        "correctness, testing, and failure handling",
    ]
    if algorithm_plan["enabled"]:
        focus_areas.append(f"algorithm pressure: {', '.join(algorithm_plan['focus_areas'][:2])}")
    if normalized.get("target_company"):
        focus_areas.append(f"{normalized['target_company']} specific pressure points")
    elif themes:
        focus_areas.append(f"role-level themes: {', '.join(themes[:3])}")
    return {
        "report_timing": "after_all_questions",
        "live_feedback": False,
        "stop_when": focus_areas,
        "question_selection": "adapt depth to the strongest project, observed risks, and company-specific evidence rather than a fixed count",
        "target_company_present": bool(normalized.get("target_company")),
        "signal_themes": themes,
        "algorithm_enabled": algorithm_plan["enabled"],
    }


def build_question_ladder(
    normalized: Dict[str, Any],
    resume: Dict[str, Any],
    repo_results: List[Dict[str, Any]],
    interview_signals: List[Dict[str, Any]],
) -> List[Dict[str, str]]:
    questions: List[Dict[str, str]] = []
    primary = next((repo for repo in repo_results if repo.get("status") == "ok"), repo_results[0] if repo_results else None)
    company = normalized.get("target_company")
    signal_themes = extract_signal_themes(interview_signals)
    algorithm_plan = build_algorithm_plan(normalized, repo_results, interview_signals)

    if primary:
        strongest_risk = primary["risks"][0] if primary["risks"] else ""
        strongest_file = pathlib.Path(primary["key_files"][0]["path"]).name if primary["key_files"] else None
        if strongest_file and strongest_risk:
            questions.append(
                {
                    "category": "code-deep-dive",
                    "question": f"In {primary['name']}, open with {strongest_file}: why is it responsible for this path, and how do you defend this tradeoff under interview pressure: {strongest_risk}",
                }
            )
        elif strongest_file:
            questions.append(
                {
                    "category": "code-deep-dive",
                    "question": f"In {primary['name']}, walk me through {strongest_file} from request or input to final output. Why is this split across modules the right one?",
                }
            )
        for pressure_point in primary.get("code_pressure_points", [])[:2]:
            questions.append({"category": "code-cross-exam", "question": pressure_point})
        for question in primary["interview_questions"][: min(4, len(primary["interview_questions"]))]:
            if "one minute" in question.lower():
                continue
            questions.append({"category": "deep-technical", "question": question})

    for repo in repo_results[1:3]:
        if repo.get("status") != "ok":
            continue
        repo_risk = repo["risks"][0] if repo["risks"] else "What is the weakest engineering decision in this repo?"
        questions.append(
            {
                "category": "cross-project",
                "question": f"Compare {repo['name']} with your main project. What did you design better here, and how would you answer concerns about this point: {repo_risk}",
            }
        )

    if resume["risks"]:
        questions.append(
            {
                "category": "resume-proof",
                "question": "Choose the strongest line on your resume and defend it with exact ownership, scale, and the code evidence that proves it.",
            }
        )

    questions.append(
        {
            "category": "failure-modes",
            "question": "What breaks first under bad input, partial dependency failure, or 10x load, and how would you detect it before users complain?",
        }
    )

    if algorithm_plan["enabled"]:
        for question in algorithm_plan["challenge_questions"][:2]:
            questions.append({"category": "algorithm-pressure", "question": question})

    if company:
        theme = signal_themes[0] if signal_themes else "system design and project depth"
        questions.append(
            {
                "category": "company-specific",
                "question": f"For a {company} {normalized['target_role']} interview, recent signals point toward {theme}. Which part of your project best proves you can handle that bar, and where would an interviewer still press you?",
            }
        )
    elif signal_themes:
        questions.append(
            {
                "category": "role-specific",
                "question": f"Recent {normalized['target_role']} interview signals emphasize {signal_themes[0]}. Which part of your project best demonstrates that?",
            }
        )

    questions.append(
        {
            "category": "improvement",
            "question": "If you had one more week before the interview, what would you redesign first, and what tradeoff stopped you from doing it already?",
        }
    )

    dynamic_limit = 5 + min(3, sum(1 for repo in repo_results if repo.get("status") == "ok"))
    if company:
        dynamic_limit += 1
    if algorithm_plan["enabled"]:
        dynamic_limit += 1
    return _dedupe_question_objects(questions)[:dynamic_limit]


def _dedupe_question_objects(questions: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    result: List[Dict[str, str]] = []
    for item in questions:
        key = item["question"]
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def build_candidate_snapshot(normalized: Dict[str, Any], resume: Dict[str, Any], repo_results: List[Dict[str, Any]]) -> str:
    repo_names = ", ".join(repo["name"] for repo in repo_results[:3]) if repo_results else "no repositories analyzed"
    return (
        f"{resume['name']} appears to be interviewing for {normalized['target_role']}. "
        f"Primary code evidence comes from {repo_names}. "
        f"Resume metrics detected: {resume['metric_count']}."
    )


def build_analysis(normalized: Dict[str, Any]) -> Dict[str, Any]:
    extracted_resume = extract_resume_text(normalized["resume_path"])
    resume = analyze_resume(extracted_resume)
    repo_collection = collect_repo_analyses(normalized)
    repo_results = repo_collection["repositories"]
    interview_signals = search_interview_signals(normalized)
    algorithm_plan = build_algorithm_plan(normalized, repo_results, interview_signals)
    avoidance_guide = build_avoidance_guide(resume, repo_results)
    interview_protocol = build_interview_protocol(normalized, repo_results, interview_signals)
    question_ladder = build_question_ladder(normalized, resume, repo_results, interview_signals)
    first_question = question_ladder[0]["question"] if question_ladder else "Walk me through the strongest project on your resume."
    return {
        "candidate_snapshot": build_candidate_snapshot(normalized, resume, repo_results),
        "resume_review": resume,
        "repositories": repo_results,
        "checkout_notes": repo_collection["checkout_notes"],
        "current_interview_signals": interview_signals,
        "algorithm_plan": algorithm_plan,
        "avoidance_guide": avoidance_guide,
        "interview_protocol": interview_protocol,
        "question_ladder": question_ladder,
        "mock_interview_plan": [
            "Questioning phase: ask realistic code-grounded questions and keep drilling until ownership, control flow, and tradeoffs are concrete",
            "Coverage phase: ensure ownership, architecture, tradeoffs, correctness, and company-specific pressure points are tested",
            "Algorithm phase: add coding pressure when the target role or recent signal suggests algorithm rounds",
            "Wrap-up phase: stop naturally once enough depth has been reached",
            "Report phase: provide the consolidated assessment only after questioning ends",
        ],
        "first_question": first_question,
    }


def render_markdown(normalized: Dict[str, Any], analysis: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("## Candidate Snapshot")
    lines.append(analysis["candidate_snapshot"])
    lines.append("")
    lines.append("## Discovery Notes")
    for note in normalized["discovery_notes"] or ["No automatic discovery notes."]:
        lines.append(f"- {note}")
    for note in analysis["checkout_notes"]:
        lines.append(f"- {note}")
    lines.append("")
    lines.append("## Interview Protocol")
    lines.append(f"- Report timing: {analysis['interview_protocol']['report_timing']}")
    lines.append(f"- Live feedback: {analysis['interview_protocol']['live_feedback']}")
    lines.append(f"- Stop when: {', '.join(analysis['interview_protocol']['stop_when'])}")
    lines.append("")
    lines.append("## Algorithm Pressure")
    algorithm_plan = analysis.get("algorithm_plan", {})
    lines.append(f"- Enabled: {algorithm_plan.get('enabled', False)}")
    lines.append(f"- Reason: {algorithm_plan.get('reason', 'No algorithm pressure summary available.')}")
    for area in algorithm_plan.get("focus_areas", [])[:4]:
        lines.append(f"- Focus area: {area}")
    for question in algorithm_plan.get("challenge_questions", [])[:2]:
        lines.append(f"- Challenge: {question}")
    lines.append("")
    lines.append("## Resume Risks")
    for item in analysis["resume_review"]["risks"] or ["No obvious resume risks detected from extracted text."]:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## Project Deep-Dive")
    for repo in analysis["repositories"]:
        lines.append(f"### {repo['name']}")
        lines.append(f"- Summary: {repo['summary']}")
        for strength in repo["strengths"][:3]:
            lines.append(f"- Strength: {strength}")
        for risk in repo["risks"][:3]:
            lines.append(f"- Risk: {risk}")
        for key_file in repo.get("key_files", [])[:2]:
            filename = pathlib.Path(key_file["path"]).name
            lines.append(f"- Key file: {filename} ({key_file['language']}) - {key_file['summary']}")
            for focus in key_file.get("focus_points", [])[:2]:
                lines.append(
                    f"- Code evidence: {focus['symbol']} [{focus['line_span']}] - {focus['reason']}"
                )
        for question in repo.get("code_pressure_points", [])[:2]:
            lines.append(f"- Code cross-exam: {question}")
        for question in repo["interview_questions"][:2]:
            lines.append(f"- Pressure question: {question}")
    lines.append("")
    lines.append("## Current Interview Signals")
    for item in analysis["current_interview_signals"][:6]:
        label = f"{item['searched_on']} | {item['title']}"
        if item["url"]:
            label += f" | {item['url']}"
        lines.append(f"- {label}")
    lines.append("")
    lines.append("## Avoidance Guide")
    for item in analysis["avoidance_guide"]:
        lines.append(f"- Trigger: {item['trigger']}")
        lines.append(f"  Risk: {item['risk']}")
        lines.append(f"  Repair: {item['repair']}")
        lines.append(f"  Proof: {item['proof']}")
    lines.append("")
    lines.append("## Mock Interview Plan")
    for item in analysis["mock_interview_plan"]:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## Question Ladder")
    for item in analysis["question_ladder"]:
        lines.append(f"- {item['category']}: {item['question']}")
    lines.append("")
    lines.append("## First Question")
    lines.append(analysis["first_question"])
    return "\n".join(lines)


def handler(payload: Dict[str, Any], context: Any = None) -> Dict[str, Any]:
    normalized = normalize_payload(payload)
    response: Dict[str, Any] = {
        "skill": "cyber-interviewer",
        "normalized_input": normalized,
        "task_brief": build_task_brief(),
    }
    if normalized["dry_run"]:
        return response
    analysis = build_analysis(normalized)
    response["analysis"] = analysis
    response["report_markdown"] = render_markdown(normalized, analysis)
    return response


def _example_payload() -> Dict[str, Any]:
    return {
        "github_username": "llljjjwww333",
        "repo_names": ["ZPblog", "StockDashboard"],
        "target_role": "backend engineer",
        "language": "zh-CN",
        "mode": "both",
        "dry_run": True,
    }


def _payload_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "auto_find_resume": not args.no_auto_find_resume,
        "output_format": args.output_format,
        "dry_run": args.dry_run,
    }
    if args.resume_path:
        payload["resume_path"] = args.resume_path
    if args.github_username:
        payload["github_username"] = args.github_username
    if args.repo_limit is not None:
        payload["repo_limit"] = args.repo_limit
    if args.repo_name:
        payload["repo_names"] = args.repo_name
    if args.include_forks:
        payload["include_forks"] = True
    if args.repo_url:
        payload["repo_urls"] = args.repo_url
    if args.local_repo_path:
        payload["local_repo_paths"] = args.local_repo_path
    if args.target_role:
        payload["target_role"] = args.target_role
    if args.target_company:
        payload["target_company"] = args.target_company
    if args.language:
        payload["language"] = args.language
    if args.mode:
        payload["mode"] = args.mode
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Cyber Interviewer runtime")
    parser.add_argument("--resume-path", help="path to the local resume PDF")
    parser.add_argument("--no-auto-find-resume", action="store_true", help="disable automatic local resume discovery")
    parser.add_argument("--github-username", help="GitHub username to auto-discover recent public repositories")
    parser.add_argument("--repo-limit", type=int, default=None, help="max number of auto-discovered repositories to include")
    parser.add_argument("--repo-name", action="append", default=[], help="specific repository name to include when using --github-username")
    parser.add_argument("--include-forks", action="store_true", help="include forked repositories during GitHub username discovery")
    parser.add_argument("--repo-url", action="append", default=[], help="GitHub repository URL, repeat to add multiple repositories")
    parser.add_argument("--local-repo-path", action="append", default=[], help="local repository path, repeat to add multiple repositories")
    parser.add_argument("--target-role", help="target role for interview prep")
    parser.add_argument("--target-company", help="target company for interview prep")
    parser.add_argument("--language", help="preferred output language")
    parser.add_argument("--mode", choices=["report", "interactive", "both"], help="interaction mode")
    parser.add_argument("--output-format", choices=["json", "markdown"], default="json", help="stdout format")
    parser.add_argument("--dry-run", action="store_true", help="skip network-heavy analysis and only print normalized inputs")
    parser.add_argument("--example", action="store_true", help="print an example output payload")
    args = parser.parse_args()

    if args.example:
        result = handler(_example_payload())
    else:
        arg_payload = _payload_from_args(args)
        if any([arg_payload.get("resume_path"), arg_payload.get("github_username"), arg_payload.get("repo_urls"), arg_payload.get("local_repo_paths"), arg_payload.get("dry_run")]):
            result = handler(arg_payload)
        else:
            raw = input().strip()
            if not raw:
                raise SystemExit("expected a JSON object on stdin")
            result = handler(json.loads(raw))

    if result["normalized_input"]["output_format"] == "markdown" and "report_markdown" in result:
        print(result["report_markdown"])
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
