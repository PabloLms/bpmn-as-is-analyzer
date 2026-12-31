"""Offline fail-closed gate for the staged Git tree and reachable local history.

Never emit file contents, commit subjects, remotes or unreviewed path names.
Successful checks are not permission to distribute.
"""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

MANIFEST = "tools/public-files.txt"
MAX_SIZE = 1_000_000
PATTERNS = {
    "clave privada": rb"-----BEGIN (?:[\w ]+ )?PRIVATE KEY-----",
    "credencial": rb"\b(?:gh[pousr]_|github_pat_|sk-(?:proj-)?|xox[baps]-)[a-z0-9_-]{19,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "clave API": rb"\b(?:AIza[0-9A-Za-z_-]{35}|glpat-[0-9A-Za-z_-]{16,}|npm_[0-9a-z]{28,})\b",
    "cabecera de autenticación": rb"\b(?:Bearer|Basic)\s+[a-z0-9._~+/=-]{16,}",
    "JWT": rb"\beyJ[\w-]{12,}\.[\w-]{10,}\.[\w-]{5,}",
    "asignación sensible": rb"""(?:\b(?:password|passwd|client[-_]?secret|access[-_]?token|api[-_]?key|secret|authorization)\b["']?\s*[:=]\s*["']?(?:bearer\s+)?)(?!\$\{|example\b|redacted\b)[a-z0-9_+./!@=-]{6,}""",
    "usuario en URL": rb"\b(?:https?|ssh|amqps?|postgresql|mysql|mongodb)://[^/\s]+:[^/\s]+@",
    "dirección interna": rb"\b(?:10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|[\w.-]+\.(?:corp|intranet|lan|internal))\b",
    "ruta de usuario": rb"(?:/(?:home|Users)/[^/\s]+/|[a-z]:[\\/]+Users[\\/]+|/mnt/[a-z]/Users/)",
    "correo": rb"\b[a-z0-9.+_-]+@[\w.-]+\.[a-z]{2,}\b",
    "escenario incrustado": rb"(?:transactionRequest" + rb"Dto|authorization" + rb"Callback|/api/trans" + rb"fers/transactions)",
    "identificador extenso": rb"(?<![\w])\d{13,19}(?![\w])",
}
RULES = {key: re.compile(value, re.I) for key, value in PATTERNS.items()}


def inspect_bytes(data):
    """Report rule and line number only. UTF-16, archives and other opaque files fail."""
    if len(data) > MAX_SIZE:
        yield "tamaño", 0
        return
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        yield "codificación", 0
        return
    if b"\0" in data:
        yield "binario", 0
        return
    for key, pattern in RULES.items():
        match = pattern.search(data)
        if match:
            yield key, 1 + data.count(b"\n", 0, match.start())


def git(root, *args):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(root), "-c", "core.fsmonitor=false", *args],
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout


def manifest(root):
    if (root / MANIFEST).is_symlink() or (root / MANIFEST).parent.is_symlink():
        raise ValueError("Lista de archivos enlazada")
    names = (root / MANIFEST).read_text(encoding="utf-8").splitlines()
    if len(names) != len({name.casefold() for name in names}) or not {"README.md", ".gitignore", MANIFEST}.issubset(names):
        raise ValueError("Lista de archivos incorrecta")
    for path in names:
        if not re.fullmatch(r"[a-zA-Z0-9_./áéíóúñÁÉÍÓÚÑ-]+", path) or any(
                part in ("", ".", "..", ".git") for part in path.casefold().split("/")):
            raise ValueError("Ruta no permitida")
    return set(names)


def inspect(path, allowed, mode, content):
    if path not in allowed:
        yield f"ruta no admitida · id {sha256(os.fsencode(path)).hexdigest()[:12]}"
        return
    if mode not in ("100644", "100755"):
        yield f"{path} · enlace o archivo especial"
        return
    for reason, line in inspect_bytes(content()):
        yield f"{path}:{line} · {reason}"


def candidate(root):
    """Collect paths as for a first commit without initializing the user's folder."""
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as workspace:
        db = Path(workspace) / "audit.git"
        git(root, "init", "--bare", "--quiet", str(db))
        data = git(root, "--git-dir=" + str(db), "--work-tree=" + str(root),
                   "-c", "core.excludesfile=" + os.devnull, "ls-files", "--others", "--exclude-standard", "-z")
    return {os.fsdecode(name) for name in data.split(b"\0") if name}


def inspect_candidate(root, allowed, names):
    for name in sorted(allowed - names):
        yield f"Falta en la selección: {name}"
    for name in sorted(names):
        path = root / name
        mode = "100644" if stat.S_ISREG(path.lstat().st_mode) else "other"
        yield from inspect(name, allowed, mode, path.read_bytes)


def git_snapshot(root, allowed):
    """Read index objects and every reachable tree; never change the index or history."""
    if not (root / ".git").exists() or git(root, "rev-parse", "--show-toplevel").strip() != os.fsencode(root):
        raise ValueError("El proyecto no es la raíz del repositorio")
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("Historia incompleta")
    seen = set()
    staged = set()

    def check_tree(data, scope):
        for entry in data.split(b"\0"):
            if not entry:
                continue
            header, raw = entry.split(b"\t", 1)
            mode, middle, end = header.decode("ascii").split()
            name = os.fsdecode(raw)
            oid = middle if scope == "índice" else end
            if scope == "índice":
                staged.add(name)
                if end != "0":
                    yield "Índice con conflictos"
            if (raw, mode, oid) in seen:
                continue
            seen.add((raw, mode, oid))
            for problem in inspect(name, allowed, mode, lambda: git(root, "cat-file", "blob", oid)):
                yield f"{scope} · {problem}"

    yield from check_tree(git(root, "ls-files", "--stage", "-z"), "índice")
    for file in git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
        if file:
            yield "Archivo nuevo sin revisar · id " + sha256(file).hexdigest()[:12]
    for name in sorted(allowed - staged):
        yield f"Falta en el índice: {name}"
    commits = git(root, "rev-list", "--all", "--reflog").decode("ascii").splitlines()
    for ref in git(root, "for-each-ref", "--format=%(refname)").splitlines():
        if any(inspect_bytes(ref)):
            yield "Nombre de referencia con datos potencialmente privados"
    for rev in commits:
        yield from check_tree(git(root, "ls-tree", "-rz", rev), "historia " + rev[:10])
        for reason, _ in inspect_bytes(git(root, "show", "--no-show-signature", "-s", "--format=%B", rev)):
            yield f"mensaje {rev[:10]} · {reason}"
    if git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z"):
        yield "Hay cambios fuera del índice"


def main():
    parser = argparse.ArgumentParser(description="Control local, sin red ni publicación.")
    parser.add_argument("--candidate", action="store_true", help="Simular los archivos de la primera importación.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        allowed = manifest(root)
        if args.candidate:
            names = candidate(root)
            print(f"Simulación local: {len(names)} candidatos. Índice e historial sin verificar.")
            issues = list(inspect_candidate(root, allowed, names))
        else:
            issues = list(git_snapshot(root, allowed))
            print("Control del índice y del historial local.")
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("BLOQUEADO: comprueba la lista, los permisos y el repositorio Git completo.", file=sys.stderr)
        return 2
    for issue in issues[:35]:
        print(issue)
    if issues:
        print(f"BLOQUEADO: {len(issues)} incidencias.")
        return 1
    print("Sin alertas automáticas. Pendientes revisión humana y autorización de publicación.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
