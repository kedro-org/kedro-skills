#!/usr/bin/env python3
"""Collect facts about a Kedro project without running it and without AI.

Usage:
  collect_facts.py [PROJECT_ROOT] [--out kedro-quality-check/facts.json] [--checks CHECKS_JSON]

Reads the project's Python source with the ast module and its catalog files as text, answers every
check in checks.json whose owner is "script", and writes facts.json with path:line evidence. It
never imports or runs project code, needs no installed dependencies and no secrets, and the same
project always gives the same facts.json. Standard library only (Python 3.9+).

A check that cannot be answered from the source alone (for example because dataset names are
remapped by namespaces) is answered "n/a" with the reason, never "yes".

Exit codes: 0 written, 2 bad input (not a Kedro project, unreadable checks file).
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = 2
NODE_CALLS = {"node", "Node"}
LLM_NODE_CALLS = {"llm_context_node", "LLMContextNode"}
PIPELINE_CALLS = {"pipeline", "Pipeline"}
NOT_NODE_CODE = {"pipeline_registry.py", "settings.py", "__main__.py", "hooks.py", "cli.py"}
MAX_FINDINGS = 25

IO_ALWAYS = {
    "read_csv", "read_parquet", "read_excel", "read_json", "read_pickle", "read_feather", "read_hdf",
    "read_sql", "read_sql_query", "read_sql_table", "read_table", "read_fwf", "read_orc", "read_xml",
    "to_parquet", "to_excel", "to_pickle", "to_feather", "to_hdf", "to_sql", "to_orc",
    "savefig", "write_html", "write_image", "write_text", "write_bytes", "read_text", "read_bytes",
    "mkdir", "makedirs", "rmtree", "touch",
}
IO_IF_TARGET = {"to_csv", "to_json", "to_html", "to_markdown", "to_string", "to_latex", "to_xml"}  # return a string without a target
IO_TARGET_KWARGS = {"path_or_buf", "path", "buf", "filepath", "filename"}
IO_MODULE_CALLS = {("np", "save"), ("np", "load"), ("np", "savez"), ("np", "savetxt"), ("np", "loadtxt"),
                   ("numpy", "save"), ("numpy", "load"), ("joblib", "dump"), ("joblib", "load"),
                   ("torch", "save"), ("torch", "load"), ("shutil", "copy"), ("shutil", "copyfile"),
                   ("shutil", "move"), ("os", "remove"), ("os", "makedirs"), ("os", "mkdir")}
WRITE_NAMES = {"savefig", "write_html", "write_image", "write_text", "write_bytes", "mkdir", "makedirs", "rmtree", "touch",
               "save", "savez", "savetxt", "dump", "copy", "copyfile", "move", "remove"}
README_PATH = re.compile(r"(?<![\w./-])((?:conf|src|data|tests|docs|notebooks)/[\w./{}<>*@-]*)")
DATASET_METHODS = {"load", "save", "exists", "release", "confirm"}
CATALOG_OR_CONFIG_CALLS = {"DataCatalog", "OmegaConfigLoader", "ConfigLoader", "TemplatedConfigLoader",
                           "KedroSession", "KedroContext", "bootstrap_project", "configure_project"}
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
TIMER_ATTRS = {"time", "perf_counter", "monotonic", "process_time", "perf_counter_ns", "monotonic_ns", "time_ns"}
TIMER_NAMES = {"perf_counter", "monotonic", "process_time", "perf_counter_ns"}
SECRET_WORDS = ("password", "passwd", "secret", "token", "api_key", "apikey", "credential")
PATH_PREFIX = re.compile(r"^(\./|\.\./|/)?(data|conf|logs|outputs?|models|reports)/", re.I)
DATA_EXT = re.compile(r"\.(csv|tsv|parquet|pq|xlsx|xls|json|jsonl|ya?ml|pkl|pickle|joblib|feather|h5|hdf5|"
                      r"txt|html|png|jpe?g|svg|pdf|docx|db|sqlite)$", re.I)
PLACEHOLDER_WHOLE = re.compile(r"(node|df|data|dataset|output|out|result|tmp|temp|test|untitled|foo|bar|baz)\d*", re.I)
PLACEHOLDER_TOKENS = {"dummy", "tmp", "untitled", "foo", "xxx"}
TEMPLATE_README = "This is your new Kedro project"
TEMPLATE_HEADINGS = {
    "overview", "rules and guidelines", "how to install dependencies", "using pip instead",
    "how to run your kedro pipeline", "how to test your kedro project", "project dependencies",
    "how to work with kedro and notebooks", "jupyter", "jupyterlab", "ipython",
    "how to ignore notebook output cells in `git`", "package your kedro project",
}
TEMPLATE_CATALOG_TEXT = ("docs.kedro.org", "Here you can define all your data", "Documentation for this file format")


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------

class Project:
    def __init__(self, root):
        self.root = Path(os.path.abspath(root))

    def rel(self, path):
        return Path(os.path.relpath(os.path.abspath(path), self.root)).as_posix()

    def where(self, path, line):
        return f"{self.rel(path)}:{line}"


def call_name(call):
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def arg(call, pos, kw):
    for k in call.keywords:
        if k.arg == kw:
            return k.value
    if pos is not None and len(call.args) > pos:
        return call.args[pos]
    return None


def has_kw(call, *kws):
    return any(k.arg in kws for k in call.keywords)


def literal_names(expr):
    """Dataset names in a node's inputs/outputs: (list of (param or None, name), dynamic)."""
    if expr is None or (isinstance(expr, ast.Constant) and expr.value is None):
        return [], False
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [(None, expr.value)], False
    if isinstance(expr, (ast.List, ast.Tuple)):
        out = []
        for e in expr.elts:
            if not (isinstance(e, ast.Constant) and isinstance(e.value, str)):
                return out, True
            out.append((None, e.value))
        return out, False
    if isinstance(expr, ast.Dict):
        out = []
        for k, v in zip(expr.keys, expr.values):
            if not (isinstance(k, ast.Constant) and isinstance(v, ast.Constant) and isinstance(v.value, str)):
                return out, True
            out.append((k.value, v.value))
        return out, False
    return [], True


def is_param(name):
    return name == "parameters" or name.startswith("params:")


def base_name(name):
    return name.split("@")[0]


def receiver_text(expr):
    if isinstance(expr, ast.Subscript):  # AbstractDataset[pd.DataFrame, pd.DataFrame]
        expr = expr.value
    parts = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name):
        parts.append(expr.id)
    elif isinstance(expr, ast.Call):
        parts.append((call_name(expr) or "") + "()")
    return ".".join(reversed(parts))


def docstring_nodes(tree):
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(id(first.value))
    return out


def exempt_classes(tree):
    """Bodies of custom dataset classes and hook classes, which may do I/O and timing."""
    skip = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.ClassDef):
            continue
        is_dataset = any(receiver_text(b).lower().endswith(("dataset", "dataset()")) for b in n.bases)
        is_hooks = any(isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and any(receiver_text(d).endswith("hook_impl") for d in m.decorator_list) for m in n.body)
        if is_dataset or is_hooks:
            for sub in ast.walk(n):
                skip.add(id(sub))
    return skip


def where_key(where):
    path, _, line = where.rpartition(":")
    return (path, int(line) if line.isdigit() else 0)


def dedupe(items):
    seen, out = set(), []
    for it in sorted(items, key=lambda x: (where_key(x["where"]), x["what"])):
        k = (it["where"], it["what"])
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out


# ---------------------------------------------------------------------------------------------
# Reading the project
# ---------------------------------------------------------------------------------------------

def kedro_settings(project):
    pyproject = project.root / "pyproject.toml"
    if not pyproject.exists():
        return None
    text = pyproject.read_text(errors="replace")
    section = re.search(r"^\[tool\.kedro\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    if not section:
        return None
    body = section.group(1)
    get = lambda key: (re.search(rf"^\s*{key}\s*=\s*[\"']([^\"']+)[\"']", body, re.M) or [None, None])[1]
    return {"package_name": get("package_name"), "source_dir": get("source_dir") or "src"}


def find_package(project):
    settings = kedro_settings(project)
    if settings is None:
        return None
    src = project.root / settings["source_dir"]
    if settings["package_name"] and (src / settings["package_name"]).is_dir():
        return src / settings["package_name"]
    candidates = sorted(p.parent for p in src.glob("*/pipeline_registry.py"))
    return candidates[0] if candidates else None


def parse_files(project, package):
    files, unparsed = {}, []
    for path in sorted(package.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            files[path] = ast.parse(path.read_bytes(), filename=str(path))
        except (SyntaxError, ValueError) as exc:
            files[path] = None
            unparsed.append({"where": project.where(path, getattr(exc, "lineno", None) or 1), "what": f"cannot parse: {exc}"})
    return files, unparsed


def import_map(tree):
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            for a in n.names:
                out[a.asname or a.name] = (n.module or "", a.name, n.level)
        elif isinstance(n, ast.Import):
            for a in n.names:
                out[a.asname or a.name.split(".")[0]] = (a.name, None, 0)
    return out


def kedro_aliases(imports):
    """Local names that mean node / llm_context_node / pipeline in this module."""
    nodes, llm, pipes = set(NODE_CALLS), set(LLM_NODE_CALLS), set(PIPELINE_CALLS)
    for alias, (module, orig, _) in imports.items():
        if orig and module.startswith("kedro.pipeline"):
            if orig in NODE_CALLS:
                nodes.add(alias)
            elif orig in LLM_NODE_CALLS:
                llm.add(alias)
            elif orig in PIPELINE_CALLS:
                pipes.add(alias)
    return nodes, llm, pipes


def module_file(package, from_file, module, level):
    if level:
        base = from_file.parent
        for _ in range(level - 1):
            base = base.parent
        parts = module.split(".") if module else []
    else:
        if not module.startswith(package.name):
            return None
        base = package.parent
        parts = module.split(".")
    target = base.joinpath(*parts) if parts else base
    for cand in (target.with_suffix(".py"), target / "__init__.py"):
        if cand.exists():
            return cand
    return None


def collect_nodes(project, package, files):
    nodes, namespaced, remapped, dynamic, helper_stages = [], [], [], 0, set()
    functions = {}
    for path, tree in files.items():
        if tree is None:
            continue
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.setdefault(n.name, []).append((path, n))
    for path, tree in files.items():
        if tree is None:
            continue
        imports = import_map(tree)
        node_names, llm_names, pipe_names = kedro_aliases(imports)
        for call in [n for n in ast.walk(tree) if isinstance(n, ast.Call)]:
            name = call_name(call)
            if name in pipe_names:
                first = arg(call, 0, "pipe") if call.args or has_kw(call, "pipe") else arg(call, 0, "nodes")
                if has_kw(call, "namespace"):
                    namespaced.append(project.where(path, call.lineno))
                if has_kw(call, "inputs", "outputs", "parameters", "namespace") and not isinstance(first, (ast.List, ast.Tuple)):
                    remapped.append(project.where(path, call.lineno))
                if isinstance(first, (ast.List, ast.Tuple)) and any(
                        not (isinstance(e, ast.Call) and call_name(e) in node_names | llm_names) for e in first.elts):
                    helper_stages.add(project.rel(path))
            if name not in node_names | llm_names or path.name == "pipeline_registry.py" and name not in node_names:
                continue
            if has_kw(call, "namespace"):
                namespaced.append(project.where(path, call.lineno))
            entry = {"stage_file": project.rel(path), "where": project.where(path, call.lineno), "line": call.lineno,
                     "name": None, "func": None, "func_where": None, "inputs": [], "outputs": [],
                     "kind": "llm_context" if name in llm_names else "node", "dynamic": False, "_fn": None}
            nm = arg(call, None, "name")
            if isinstance(nm, ast.Constant) and isinstance(nm.value, str):
                entry["name"] = nm.value
            elif nm is not None:
                entry["dynamic"] = True
            if name in llm_names:
                ins = []
                llm = arg(call, None, "llm")
                if isinstance(llm, ast.Constant) and isinstance(llm.value, str):
                    ins.append((None, llm.value))
                prompts, dyn = literal_names(arg(call, None, "prompts"))
                ins += prompts
                tools = arg(call, None, "tools")
                if isinstance(tools, (ast.List, ast.Tuple)):
                    for t in tools.elts:
                        if isinstance(t, ast.Call):
                            for a in t.args[1:]:
                                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                                    ins.append((None, a.value))
                                else:
                                    dyn = True
                        else:
                            dyn = True
                elif tools is not None:
                    dyn = True
                outs, dyn2 = literal_names(arg(call, None, "outputs"))
                entry["inputs"], entry["outputs"] = ins, [o for _, o in outs]
                entry["dynamic"] |= dyn or dyn2
            else:
                ins, dyn1 = literal_names(arg(call, 1, "inputs"))
                outs, dyn2 = literal_names(arg(call, 2, "outputs"))
                entry["inputs"], entry["outputs"] = ins, [o for _, o in outs]
                entry["dynamic"] |= dyn1 or dyn2
                entry["func"], fn, fn_path = resolve_func(package, path, arg(call, 0, "func"), imports, functions)
                entry["_fn"] = fn
                if fn is not None:
                    entry["func_where"] = project.where(fn_path, fn.lineno)
            dynamic += entry["dynamic"]
            nodes.append(entry)
    nodes.sort(key=lambda e: (e["stage_file"], e["line"]))
    return nodes, sorted(set(namespaced)), sorted(set(remapped)), dynamic, sorted(helper_stages)


def resolve_func(package, path, fexpr, imports, functions):
    if isinstance(fexpr, ast.Name):
        original, mod_file = fexpr.id, None
        if fexpr.id in imports:
            module, orig, level = imports[fexpr.id]
            original = orig or fexpr.id
            mod_file = module_file(package, path, module, level)
        cands = functions.get(original, [])
        exact = [c for c in cands if mod_file is not None and c[0] == mod_file]
        same_dir = [c for c in cands if c[0].parent == path.parent]
        for group in (exact, same_dir if len(same_dir) == 1 else [], cands if len(cands) == 1 else []):
            if group:
                return original, group[0][1], group[0][0]
        return original, None, None
    if isinstance(fexpr, ast.Attribute):
        original = fexpr.attr
        cands = functions.get(original, [])
        if isinstance(fexpr.value, ast.Name) and fexpr.value.id in imports:
            module, orig, level = imports[fexpr.value.id]
            mod = module if orig is None else (f"{module}.{orig}" if module else orig)
            mod_file = module_file(package, path, mod, level)
            exact = [c for c in cands if c[0] == mod_file]
            if exact:
                return original, exact[0][1], exact[0][0]
        if len(cands) == 1:
            return original, cands[0][1], cands[0][0]
        return original, None, None
    return (ast.unparse(fexpr) if fexpr is not None else None), None, None


def function_facts(fn):
    used = set()
    for stmt in fn.body:
        for n in ast.walk(stmt):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                used.add(n.id)
    doc = ast.get_docstring(fn)
    return {"positional": [a.arg for a in fn.args.posonlyargs + fn.args.args], "used": used,
            "has_var": fn.args.vararg is not None or fn.args.kwarg is not None,
            "docstring": bool(doc and doc.strip())}


def unused_inputs(entry):
    fn = entry["_fn"]
    if fn is None or entry["dynamic"]:
        return None
    ff = function_facts(fn)
    if ff["has_var"]:
        return None
    if entry["inputs"] and entry["inputs"][0][0] is not None:
        return [(p, ds) for p, ds in entry["inputs"] if p not in ff["used"]]
    if len(entry["inputs"]) > len(ff["positional"]):
        return None
    return [(p, ds) for p, (_, ds) in zip(ff["positional"], entry["inputs"]) if p not in ff["used"]]


# ---------------------------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------------------------

TOP_KEY = re.compile(r"""^(?P<key>"[^"]+"|'[^']+'|[^\s#'"][^:#]*?)\s*:(?:\s+(?P<rest>.*))?$""")
CHILD = re.compile(r"^(?P<indent>\s+)(?P<key>[A-Za-z_<][\w<]*)\s*:\s*(?P<value>.*)$")


def catalog_files(env_dir):
    out = []
    for p in sorted(env_dir.rglob("*")):
        if p.suffix in (".yml", ".yaml") and p.is_file() and any(part.startswith("catalog") for part in p.relative_to(env_dir).parts):
            out.append(p)
    return out


def comment_above(lines, i):
    """True if line i (1-based) has a real comment directly above it (no blank line, column 0, not the template header)."""
    j = i - 2
    if j < 0 or not lines[j].startswith("#"):
        return False
    block = []
    while j >= 0 and lines[j].startswith("#"):
        block.append(lines[j])
        j -= 1
    return not any(t in line for line in block for t in TEMPLATE_CATALOG_TEXT)


def parse_catalog(project, env_dir):
    entries, anchors = [], {}
    for path in catalog_files(env_dir):
        lines = path.read_text(errors="replace").splitlines()
        current = None
        for i, raw in enumerate(lines, 1):
            if not raw.strip() or raw.lstrip().startswith("#") or raw.strip() == "---":
                continue
            if not raw[0].isspace():
                m = TOP_KEY.match(raw)
                if not m:
                    current = None
                    continue
                key = m.group("key").strip().strip("'\"")
                rest = (m.group("rest") or "").strip()
                current = {"name": key, "where": project.where(path, i), "type": None, "filepath": None,
                           "merge": None, "has_data": False, "body": [],
                           "documented": bool(re.search(r"\s#", " " + rest)) or comment_above(lines, i)}
                flow = re.search(r"\btype\s*:\s*([\w.]+)", rest)
                if rest.startswith("{") and flow:
                    current["type"] = flow.group(1)
                anchor = re.search(r"&([\w-]+)", rest)
                if anchor:
                    anchors[anchor.group(1)] = current
                entries.append(current)
                continue
            if current is None:
                continue
            current["body"].append(raw.split(" #")[0].rstrip())
            m = CHILD.match(raw)
            if not m:
                continue
            k, v = m.group("key"), m.group("value").split(" #")[0].strip().strip("'\"")
            if k == "type" and current["type"] is None:
                current["type"] = v
            elif k == "filepath" and current["filepath"] is None:
                current["filepath"] = v
            elif k == "data":
                current["has_data"] = True
            elif k == "<<" and v.startswith("*"):
                current["merge"] = v[1:]
    for e in entries:
        if e["type"] is None and e["merge"] in anchors:
            e["type"] = anchors[e["merge"]]["type"]
            e["filepath"] = e["filepath"] or anchors[e["merge"]]["filepath"]
    real = [e for e in entries if not e["name"].startswith("_")]
    for e in real:
        e["memory"] = e["type"] is not None and e["type"].split(".")[-1] in ("MemoryDataset", "MemoryDataSet")
        e["factory"] = "{" in e["name"]
    return real


def pattern_regex(pattern):
    out = ""
    for part in re.split(r"(\{[^{}]*\})", pattern):
        out += "(.+?)" if part.startswith("{") and part.endswith("}") else re.escape(part)
    return re.compile("^" + out + "$")


def pattern_rank(pattern):
    """Kedro's CatalogConfigResolver order: more literal characters, then more placeholders, then alphabetical."""
    literal = len(re.sub(r"\{[^{}]*\}", "", pattern))
    return (-literal, -len(re.findall(r"\{[^{}]*\}", pattern)), pattern)


class Catalog:
    def __init__(self, entries):
        self.entries = entries
        self.explicit = {}
        for e in entries:
            if not e["factory"]:
                self.explicit.setdefault(e["name"], e)
        self.factories = sorted((e for e in entries if e["factory"]), key=lambda e: pattern_rank(e["name"]))
        self._regex = {e["name"]: pattern_regex(e["name"]) for e in self.factories}

    def lookup(self, name):
        for key in (name, base_name(name)):
            if key in self.explicit:
                return self.explicit[key]
        for e in self.factories:
            if self._regex[e["name"]].match(name):
                return e
        return None


class Catalogs:
    """conf/base plus every other environment except local."""

    def __init__(self, project):
        conf = project.root / "conf"
        self.base = Catalog(parse_catalog(project, conf / "base") if (conf / "base").is_dir() else [])
        self.envs = {}
        if conf.is_dir():
            for env in sorted(p for p in conf.iterdir() if p.is_dir() and p.name not in ("base", "local")):
                self.envs[env.name] = Catalog(parse_catalog(project, env))

    def resolve(self, name):
        e = self.base.lookup(name)
        if e is not None and not e["memory"]:
            return {"declared": True, "persisted": True, "preset": False, "via": e["where"]}
        for env, cat in self.envs.items():
            x = cat.lookup(name)
            if x is not None and not x["memory"]:
                return {"declared": True, "persisted": True, "preset": False, "via": f"{x['where']} (env {env})"}
        if e is not None:
            return {"declared": True, "persisted": False, "preset": e["has_data"], "via": e["where"]}
        return {"declared": False, "persisted": False, "preset": False, "via": None}


# ---------------------------------------------------------------------------------------------
# Code scans
# ---------------------------------------------------------------------------------------------

def node_code_files(files, package):
    out = []
    for path, tree in files.items():
        if tree is None or path.name in NOT_NODE_CODE or "hooks" in path.relative_to(package).parts[:-1]:
            continue
        if path.name == "pipeline.py":
            continue
        if any(isinstance(n, ast.ImportFrom) and n.module == "kedro.framework.hooks" for n in ast.walk(tree)):
            continue
        out.append((path, tree))
    return out


def is_log_call(call):
    if not isinstance(call.func, ast.Attribute) or call.func.attr not in LOG_METHODS:
        return False
    return "log" in receiver_text(call.func.value).lower()


def scan_node_code(project, code_files):
    io, data_use, paths, timers, prints, leaks, logs = [], [], [], [], [], [], []
    for path, tree in code_files:
        skip = exempt_classes(tree) | docstring_nodes(tree)
        in_fstring = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
        io_lines = set()
        dataset_vars = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                        and (call_name(n.value) or "").lower().endswith("dataset") for t in n.targets if isinstance(t, ast.Name)}
        for n in ast.walk(tree):
            if id(n) in skip or not isinstance(n, ast.Call):
                continue
            name = call_name(n)
            recv = receiver_text(n.func.value) if isinstance(n.func, ast.Attribute) else ""
            where = project.where(path, n.lineno)
            hit, write = None, False
            if isinstance(n.func, ast.Name) and name == "open":
                hit = "open()"
                mode = arg(n, 1, "mode")
                write = isinstance(mode, ast.Constant) and isinstance(mode.value, str) and any(m in mode.value for m in "wax+")
            elif isinstance(n.func, ast.Attribute) and name in IO_ALWAYS:
                hit = f".{name}()"
            elif isinstance(n.func, ast.Attribute) and name in IO_IF_TARGET and (
                    n.args or any(k.arg in IO_TARGET_KWARGS for k in n.keywords)):
                hit = f".{name}(...) to a file"
            elif isinstance(n.func, ast.Attribute) and (recv, name) in IO_MODULE_CALLS:
                hit = f"{recv}.{name}()"
            if hit:
                write = write or name.startswith("to_") or name in WRITE_NAMES
                io.append({"where": where, "what": hit, "write": write})
                io_lines.add(where)
            if isinstance(n.func, ast.Attribute) and name in DATASET_METHODS and (
                    "catalog" in recv.split(".")[-1].lower() or recv.lower().endswith("dataset()")
                    or recv in dataset_vars):
                data_use.append({"where": where, "what": f"{recv}.{name}()"})
            elif name in CATALOG_OR_CONFIG_CALLS:
                data_use.append({"where": where, "what": f"{name}(...)"})
            if (isinstance(n.func, ast.Attribute) and recv == "time" and name in TIMER_ATTRS) or (
                    isinstance(n.func, ast.Name) and name in TIMER_NAMES):
                timers.append({"where": where, "what": f"{(recv + '.') if recv else ''}{name}()"})
            if isinstance(n.func, ast.Name) and name in ("print", "pprint"):
                prints.append({"where": where, "what": f"{name}()"})
            if is_log_call(n) or (isinstance(n.func, ast.Attribute) and recv == "logging" and name == "getLogger"):
                logs.append({"where": where, "what": f"{recv}.{name}()"})
        for n in ast.walk(tree):
            if id(n) in skip:
                continue
            text = None
            if isinstance(n, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in n.values)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in in_fstring:
                text = n.value
            if text and len(text) <= 200 and not re.search(r"\s", text) and not text.startswith(("http:", "https:")):
                where = project.where(path, n.lineno)
                if (PATH_PREFIX.search(text) or DATA_EXT.search(text)) and where not in io_lines:
                    paths.append({"where": where, "what": repr(text)})
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and id(n) not in skip):
            frames = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
                      if a.annotation is not None and receiver_text(a.annotation).endswith("DataFrame")}
            for call in (c for c in ast.walk(fn) if isinstance(c, ast.Call)):
                if not (is_log_call(call) or (isinstance(call.func, ast.Name) and call.func.id in ("print", "pprint"))):
                    continue
                for a in list(call.args) + [k.value for k in call.keywords]:
                    for sub in ast.walk(a):
                        if isinstance(sub, ast.FormattedValue):
                            continue
                        if isinstance(sub, ast.Name) and sub.id in frames and _passed_whole(a, sub):
                            leaks.append({"where": project.where(path, call.lineno), "what": f"logs the whole DataFrame '{sub.id}'"})
                        txt = receiver_text(sub).lower() if isinstance(sub, (ast.Name, ast.Attribute)) else ""
                        if txt and any(w in txt for w in SECRET_WORDS):
                            leaks.append({"where": project.where(path, call.lineno), "what": f"logs '{receiver_text(sub)}'"})
    return {k: dedupe(v) for k, v in
            {"io": io, "data_use": data_use, "paths": paths, "timers": timers, "prints": prints, "leaks": leaks, "logs": logs}.items()}


def _passed_whole(arg_expr, name_node):
    """The DataFrame itself is passed (df, f'{df}', str(df)), not df.shape, len(df) or df.columns."""
    for parent in ast.walk(arg_expr):
        for child in ast.iter_child_nodes(parent):
            if child is name_node:
                if isinstance(parent, ast.Attribute):
                    return False
                if isinstance(parent, ast.Call) and call_name(parent) in ("len", "type", "id", "isinstance"):
                    return False
                if isinstance(parent, ast.Subscript):
                    return False
    return True


def registered_pipelines(project, package, files, nodes):
    registry = package / "pipeline_registry.py"
    tree = files.get(registry)
    if tree is None:
        return None, "no readable pipeline_registry.py"
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "register_pipelines"), None)
    if fn is None:
        return None, "no register_pipelines() function"
    keys, returned = set(), set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Name):
            returned.add(n.value.id)
    for n in ast.walk(fn):
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Dict):
            keys |= {k.value for k in n.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id in returned and isinstance(n.value, ast.Dict):
                    keys |= {k.value for k in n.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
                if (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id in returned
                        and isinstance(t.slice, ast.Constant) and isinstance(t.slice.value, str)):
                    keys.add(t.slice.value)
    how = "names returned by register_pipelines()"
    if any(isinstance(n, ast.Call) and call_name(n) == "find_pipelines" for n in ast.walk(fn)):
        keys |= {Path(e["stage_file"]).parent.name for e in nodes
                 if Path(e["stage_file"]).name == "pipeline.py" and Path(e["stage_file"]).parent.parent.name == "pipelines"}
        how = "find_pipelines() plus names set in register_pipelines()"
    return sorted(keys - {"__default__"}), how


def registered_hooks(project, package, files):
    """Hook classes named in a non-empty HOOKS in settings.py, or kedro.hooks entry points in pyproject.toml."""
    found = []
    tree = files.get(package / "settings.py")
    if tree is not None:
        for n in tree.body:
            if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "HOOKS" for t in n.targets)
                    and isinstance(n.value, (ast.Tuple, ast.List)) and n.value.elts):
                found += [f"{ast.unparse(e)} (settings.py:{n.lineno})" for e in n.value.elts]
    text = (project.root / "pyproject.toml").read_text(errors="replace")
    section = re.search(r"^\[project\.entry-points\.[\"']kedro\.hooks[\"']\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    if section:
        found += [f"{m.group(1)} (pyproject.toml entry point)" for m in re.finditer(r"^\s*([\w.-]+)\s*=", section.group(1), re.M)]
    return found, "HOOKS in settings.py is missing or empty and pyproject.toml has no kedro.hooks entry point"


def gitignore_matcher(root):
    """A small .gitignore reader. A file is ignored if a folder above it is ignored, else by the last
    pattern that matches it; '!' re-includes, a trailing '/' matches folders only, a '/' inside anchors to the root."""
    import fnmatch
    rules = []
    gi = root / ".gitignore"
    if gi.exists():
        for line in gi.read_text(errors="replace").splitlines():
            line = line.rstrip()
            if not line or line.startswith("#"):
                continue
            neg = line.startswith("!")
            pat = line[1:] if neg else line
            dir_only = pat.endswith("/")
            pat = pat.rstrip("/")
            rules.append((neg, pat.lstrip("/"), dir_only, "/" in pat))

    def match(path, is_dir):
        result = None
        for neg, pat, dir_only, anchored in rules:
            if dir_only and not is_dir:
                continue
            if fnmatch.fnmatch(path if anchored else path.rsplit("/", 1)[-1], pat):
                result = not neg
        return bool(result)

    def ignored(path):
        parts = path.split("/")
        if any(match("/".join(parts[:k]), True) for k in range(1, len(parts))):
            return True
        return match(path, "." not in parts[-1])
    return ignored


def placeholder(name):
    base = base_name(re.split(r"[.:]", name)[-1])
    if PLACEHOLDER_WHOLE.fullmatch(base):
        return True
    tokens = [t.lower() for t in base.split("_") if t]
    return any(t in PLACEHOLDER_TOKENS for t in tokens) or any(re.fullmatch(r"final\d+", t) for t in tokens)


def readme_is_template(text):
    if TEMPLATE_README not in text:
        return False
    headings = [re.sub(r"^#+\s*", "", l).strip().lower() for l in text.splitlines() if re.match(r"^#{2,}\s", l)]
    return all(h in TEMPLATE_HEADINGS for h in headings)


def project_hash(project, package):
    h = hashlib.sha256()
    paths = sorted(list(package.rglob("*.py")) + list((project.root / "conf").rglob("*.y*ml"))
                   + [p for p in project.root.glob("README*")] + [project.root / "pyproject.toml"])
    for p in paths:
        if p.is_file() and "__pycache__" not in p.parts and "local" not in p.relative_to(project.root).parts[:2]:
            h.update(project.rel(p).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


# ---------------------------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------------------------

def answer(ok, detail, findings=(), na=False, note=""):
    findings = list(findings)
    return {"answer": "n/a" if na else ("yes" if ok else "no"), "detail": detail + (f" {note}" if note else ""),
            "evidence": [f["where"] for f in findings[:MAX_FINDINGS]], "findings": findings[:MAX_FINDINGS],
            "count": len(findings)}


def compute(project):
    package = find_package(project)
    if package is None:
        raise ValueError(f"{project.root} is not a Kedro project (no [tool.kedro] in pyproject.toml or no package folder)")
    files, unparsed = parse_files(project, package)
    nodes, namespaced, remapped, dynamic, helper_stages = collect_nodes(project, package, files)
    cats = Catalogs(project)
    scan = scan_node_code(project, node_code_files(files, package))
    registered, registry_how = registered_pipelines(project, package, files, nodes)
    renamed = sorted(set(namespaced) | set(remapped))
    rename_reason = (f"Dataset names are remapped by namespace/inputs/outputs at {', '.join(renamed[:3])}, "
                     "so this cannot be checked from the source alone.") if renamed else ""
    parse_note = f"{len(unparsed)} file(s) could not be parsed and were skipped." if unparsed else ""
    node_note = f"{dynamic} node(s) could not be read statically and were skipped." if dynamic else ""
    a = {}

    # FA-02 Data catalog
    io_items = [{"where": f["where"], "what": f["what"]} for f in scan["io"]]
    a["FA-02.1"] = answer(not io_items, f"{len(io_items)} file read/write call(s) in node code." if io_items
                          else "No file reads or writes in node code.", io_items, note=parse_note)
    a["FA-02.2"] = answer(not scan["data_use"], f"{len(scan['data_use'])} direct dataset/catalog/config use(s) in node code."
                          if scan["data_use"] else "Node code does not load datasets or build config itself.",
                          scan["data_use"], note=parse_note)
    a["FA-02.3"] = answer(not scan["paths"], f"{len(scan['paths'])} hard-coded data path(s) in node code." if scan["paths"]
                          else "No hard-coded data paths in node code.", scan["paths"], note=parse_note)
    by_path = {}
    for e in cats.base.entries:
        if e["filepath"] and not e["factory"]:
            by_path.setdefault(e["filepath"], []).append(e)
    shared = []
    for fp, es in sorted(by_path.items()):
        if len({base_name(e["name"]) for e in es}) > 1:
            shared += [{"where": e["where"], "what": f"{e['name']} shares filepath {fp}"} for e in es]
    a["FA-02.4"] = answer(not shared, f"{len({s['what'].split(' shares filepath ')[1] for s in shared})} filepath(s) used by more "
                          "than one catalog entry." if shared else "Every catalog filepath belongs to one dataset.",
                          shared, na=not cats.base.entries)
    groups = {}
    for e in cats.base.entries:
        b = base_name(e["name"])
        if e["factory"] or not e["filepath"] or not e["type"] or b not in e["filepath"]:
            continue
        groups.setdefault((e["type"], e["filepath"].replace(b, "{name}"),
                           tuple(line.replace(b, "{name}") for line in e["body"])), []).append(e)
    repeat = []
    for (typ, fp, _), es in sorted(groups.items()):
        if len(es) >= 3:
            repeat += [{"where": e["where"], "what": f"{e['name']}: one of {len(es)} {typ.split('.')[-1]} entries at {fp}"} for e in es]
    a["FA-02.5"] = answer(not repeat, "Repeated catalog entries could be one dataset factory." if repeat
                          else "No group of 3+ entries that a factory should replace.", repeat, na=not cats.base.entries)

    # PE-04 Unused inputs and thrown-away outputs
    unused_disk, unused_other, unknown = [], [], 0
    for e in nodes:
        u = unused_inputs(e) if e["kind"] == "node" else []
        if u is None:
            unknown += 1
            continue
        for param, ds in u:
            item = {"where": e["where"], "what": f"{e['name'] or e['func']}: input '{ds}' (parameter '{param}') is never read"}
            persisted = not is_param(ds) and (cats.resolve(ds)["persisted"] or (renamed and any(
                x["name"].endswith("." + ds) and not x["memory"] for x in cats.base.entries)))
            (unused_disk if persisted else unused_other).append(item)
    skip_note = f"{unknown} node(s) could not be checked (function not found, *args or dynamic inputs)." if unknown else ""
    a["PE-04.1"] = answer(not unused_disk, f"{len(unused_disk)} saved input(s) declared and never read." if unused_disk
                          else "No node declares a saved dataset it does not read.", unused_disk, note=skip_note)
    a["PE-04.2"] = answer(not unused_other, f"{len(unused_other)} parameter or in-memory input(s) declared and never read."
                          if unused_other else "Every parameter and in-memory input is read.", unused_other, note=skip_note)
    consumed = {ds for e in nodes for _, ds in e["inputs"]}
    thrown = [{"where": e["where"], "what": f"output '{o}' of {e['name'] or e['func']} is neither used nor saved"}
              for e in nodes for o in e["outputs"] if o not in consumed and not cats.resolve(o)["persisted"]]
    if renamed:
        a["FA-02.6"] = answer(True, rename_reason, na=True)
    else:
        a["FA-02.6"] = answer(not thrown, f"{len(thrown)} output(s) computed and then thrown away." if thrown
                              else "Every node output is used or saved.", thrown, note=node_note)
    writes = [{"where": f["where"], "what": f["what"]} for f in scan["io"] if f["write"]]
    a["PE-04.3"] = answer(not writes, f"{len(writes)} file write(s) in node code outside the catalog." if writes
                          else "No file writes in node code outside the catalog.", writes, note=parse_note)

    # MA-02 Pipeline design
    if registered is None:
        a["MA-02.1"] = answer(True, f"Could not read the pipeline registry ({registry_how}).", na=True)
    else:
        ok = len(nodes) <= 5 or len(registered) >= 2
        a["MA-02.1"] = answer(ok, f"{len(nodes)} node(s); {len(registered)} named pipeline(s) via {registry_how}: "
                              f"{', '.join(registered) or 'none'}.",
                              [] if ok else [{"where": project.rel(package / "pipeline_registry.py") + ":1",
                                              "what": "more than 5 nodes but fewer than 2 named pipelines"}])
    unnamed = [{"where": e["where"], "what": f"node for {e['func'] or e['kind']} has no name="} for e in nodes if not e["name"]]
    a["MA-02.2"] = answer(not unnamed, f"{len(unnamed)} of {len(nodes)} node(s) have no explicit name." if unnamed
                          else f"All {len(nodes)} nodes have an explicit name.", unnamed, na=not nodes)
    writers = {}
    for e in nodes:
        for o in e["outputs"]:
            writers.setdefault(base_name(o), []).append(e)
    multi = [{"where": e["where"], "what": f"'{o}' is written by {len(es)} nodes"}
             for o, es in sorted(writers.items()) if len(es) > 1 for e in es]
    if renamed:
        a["MA-02.3"] = answer(True, rename_reason, na=True)
    else:
        a["MA-02.3"] = answer(not multi, f"{len({m['what'] for m in multi})} dataset(s) written by more than one node." if multi
                              else "Every dataset is written by at most one node.", multi, na=not nodes, note=node_note)
    ns_files = {w.rsplit(":", 1)[0] for w in renamed}
    by_stage = {}
    for e in nodes:
        if e["func"] and e["stage_file"] not in ns_files:
            by_stage.setdefault(e["stage_file"], set()).add((e["func"], (e["func_where"] or "?").rsplit(":", 1)[0]))
    copies = []
    stages = sorted(by_stage)
    for i, s1 in enumerate(stages):
        for s2 in stages[i + 1:]:
            common = sorted(f for f, _ in by_stage[s1] & by_stage[s2])
            if len(common) >= 2:
                copies.append({"where": f"{s2}:1", "what": f"{s1} and {s2} share node functions {', '.join(common)}"})
    a["MA-02.4"] = answer(not copies, f"{len(copies)} pair(s) of pipeline modules reuse 2+ node functions without a namespace."
                          if copies else (f"No pipeline module repeats another's node functions ({len(stages)} compared)."
                                          if len(stages) >= 2 else "Fewer than 2 pipeline modules without a namespace to compare."),
                          copies, na=len(stages) < 2)
    alone, skipped = [], [s for s in sorted({e["stage_file"] for e in nodes}) if s in helper_stages]
    checked = [s for s in sorted({e["stage_file"] for e in nodes}) if s not in helper_stages]
    for sf in checked:
        stage_nodes = [e for e in nodes if e["stage_file"] == sf]
        produced = {o for e in stage_nodes for o in e["outputs"]}
        for e in stage_nodes:
            for _, ds in e["inputs"]:
                if is_param(ds) or ds in produced:
                    continue
                r = cats.resolve(ds)
                if not (r["persisted"] or r["preset"]):
                    alone.append({"where": e["where"], "what": f"{sf} needs '{ds}' from outside, which is "
                                  f"{'an in-memory dataset' if r['declared'] else 'not in the catalog (in memory)'}"})
    stage_note = f"{len(skipped)} pipeline module(s) build nodes through helper functions and were skipped." if skipped else ""
    if renamed:
        a["MA-02.5"] = answer(True, rename_reason, na=True)
    else:
        a["MA-02.5"] = answer(not alone, f"{len(alone)} input(s) from outside a pipeline module are not saved on disk." if alone
                              else f"Each of the {len(checked)} pipeline module(s) checked can run on its own.",
                              alone, na=not checked, note=" ".join(x for x in (stage_note, node_note) if x))

    # MA-04 Hooks and logging
    a["MA-04.1"] = answer(not scan["prints"], f"{len(scan['prints'])} print() call(s) in node code." if scan["prints"]
                          else "No print() calls in node code.", scan["prints"], note=parse_note)
    a["MA-04.2"] = answer(not scan["timers"], f"{len(scan['timers'])} ad hoc timer call(s) in node code." if scan["timers"]
                          else "No ad hoc timers in node code.", scan["timers"], note=parse_note)
    a["MA-04.3"] = answer(not scan["leaks"], f"{len(scan['leaks'])} logging/print call(s) pass a whole DataFrame or a secret."
                          if scan["leaks"] else "No logging or print call passes a whole DataFrame or a secret.",
                          scan["leaks"], note=parse_note)
    a["MA-04.4"] = answer(bool(scan["logs"]), f"{len(scan['logs'])} logging call(s) in node code." if scan["logs"]
                          else "Node code never uses the logging module.",
                          [] if scan["logs"] else [{"where": project.rel(package), "what": "no logging in node code"}],
                          na=not nodes)

    hooks, hooks_how = registered_hooks(project, package, files)
    a["MA-04.5"] = answer(bool(hooks), f"Hooks registered: {', '.join(hooks)}." if hooks
                          else f"No hooks registered ({hooks_how}). Hooks from installed plugins cannot be seen from the source.",
                          [] if hooks else [{"where": project.rel(package / "settings.py"), "what": "no HOOKS"}])

    # MA-05 Docs
    readme = next(iter(sorted(p for p in project.root.glob("README*") if p.is_file())), None)
    text = readme.read_bytes().decode("utf-8", errors="replace") if readme else ""
    if readme is None:
        a["MA-05.1"] = answer(False, "There is no README.", [{"where": "README.md", "what": "missing"}])
    else:
        line = next((i for i, l in enumerate(text.splitlines(), 1) if TEMPLATE_README in l), None)
        tmpl = readme_is_template(text)
        a["MA-05.1"] = answer(not tmpl, "README is the unedited kedro new template." if tmpl else "README is project-specific.",
                              [{"where": project.where(readme, line), "what": "template text"}] if tmpl else [])
    run_line = next((i for i, l in enumerate(text.splitlines(), 1) if "kedro run" in l), None)
    a["MA-05.2"] = answer(run_line is not None, "README mentions kedro run." if run_line else "README does not say how to run the project.",
                          [] if run_line else [{"where": project.rel(readme) if readme else "README.md", "what": "no `kedro run`"}])
    if readme is None:
        a["MA-05.6"] = answer(True, "There is no README.", na=True)
    else:
        ignored = gitignore_matcher(project.root)
        stale, checked_paths = [], set()
        for i, l in enumerate(text.splitlines(), 1):
            if re.match(r"^\s*(file)?path\s*:|^\s*filename\s*:", l):  # a dataset location in an example catalog
                continue
            for m in README_PATH.finditer(l):
                path = m.group(1).rstrip(".,:;)'\"`")
                if not path or re.search(r"[{}<>*]|\.\.\.", path) or path in checked_paths:
                    continue
                checked_paths.add(path)
                if ignored(path.rstrip("/")) or (project.root / path).exists():
                    continue
                stale.append({"where": project.where(readme, i), "what": f"names {path}, which does not exist"})
        a["MA-05.6"] = answer(not stale, f"{len(stale)} of {len(checked_paths)} project path(s) named in the README do not exist."
                              if stale else (f"All {len(checked_paths)} project path(s) named in the README exist." if checked_paths
                                             else "The README names no project paths."),
                              stale, na=not checked_paths)
    funcs = {e["func_where"]: (e["func"], function_facts(e["_fn"])["docstring"]) for e in nodes if e["_fn"] is not None}
    if funcs:
        with_doc = sum(1 for _, d in funcs.values() if d)
        missing = [{"where": w, "what": f"{f} has no docstring"}
                   for w, (f, d) in sorted(funcs.items(), key=lambda kv: where_key(kv[0])) if not d]
        a["MA-05.3"] = answer(with_doc / len(funcs) >= 0.8, f"{with_doc} of {len(funcs)} node functions have a docstring "
                              f"({round(100 * with_doc / len(funcs))}%).", missing)
    else:
        a["MA-05.3"] = answer(True, "No node functions could be found.", na=True)
    names = {}
    for e in nodes:
        for n in ([e["name"]] if e["name"] else []) + [ds for _, ds in e["inputs"]] + e["outputs"]:
            names.setdefault(n, e["where"])
    for c in cats.base.entries:
        if not c["factory"]:
            names.setdefault(c["name"], c["where"])
    bad = [{"where": w, "what": f"placeholder name '{n}'"} for n, w in sorted(names.items()) if not is_param(n) and placeholder(n)]
    a["MA-05.4"] = answer(not bad, f"{len(bad)} placeholder name(s)." if bad else "No placeholder names.", bad, na=not names)
    if cats.base.entries:
        documented = sum(1 for e in cats.base.entries if e["documented"])
        undocumented = [{"where": e["where"], "what": f"{e['name']} has no comment"} for e in cats.base.entries if not e["documented"]]
        a["MA-05.5"] = answer(documented * 2 >= len(cats.base.entries),
                              f"{documented} of {len(cats.base.entries)} catalog entries have a comment.", undocumented)
    else:
        a["MA-05.5"] = answer(True, "No catalog entries in conf/base.", na=True)

    facts = {
        "package": project.rel(package),
        "project_sha256": project_hash(project, package),
        "registered_pipelines": registered,
        "renamed_by_namespace_or_remap": renamed,
        "stages_built_by_helpers": skipped,
        "nodes_not_read_statically": dynamic,
        "unparsed_files": unparsed,
        "nodes": [{k: v for k, v in e.items() if not k.startswith("_") and k not in ("line", "inputs")}
                  | {"inputs": [ds for _, ds in e["inputs"]]} for e in nodes],
        "catalog": [{"name": e["name"], "type": e["type"], "persisted": not e["memory"], "where": e["where"],
                     "documented": e["documented"]} for e in cats.base.entries],
    }
    return a, facts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", nargs="?", default=".")
    ap.add_argument("--out", default="kedro-quality-check/facts.json")
    ap.add_argument("--checks", default=str(HERE.parent / "checks.json"))
    args = ap.parse_args()
    project = Project(args.root)
    try:
        checks_bytes = Path(args.checks).read_bytes()
        checks = json.loads(checks_bytes)
        answers, facts = compute(project)
    except (OSError, ValueError) as exc:
        print(f"collect_facts: {exc}", file=sys.stderr)
        sys.exit(2)
    all_checks = [c for crit in checks["criteria"].values() for c in crit["checks"]]
    script_ids = sorted(c["id"] for c in all_checks if c["owner"] == "script")
    missing = [cid for cid in script_ids if cid not in answers]
    if missing:
        print(f"collect_facts: no code for script checks {', '.join(missing)}", file=sys.stderr)
        sys.exit(2)
    out = {
        "tool": "collect_facts.py", "version": VERSION, "checks_version": checks.get("version"),
        "checks_sha256": hashlib.sha256(checks_bytes).hexdigest(),
        "answers": {cid: answers[cid] for cid in script_ids},
        "to_answer": [{"id": c["id"], "severity": c["severity"], "text": c["text"], "na_allowed": bool(c.get("na_allowed"))}
                      for c in all_checks if c["owner"] == "ai"],
        "facts": facts,
    }
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = project.root / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2) + "\n")
    no = [cid for cid, x in out["answers"].items() if x["answer"] == "no"]
    print(f"wrote {out_path}: {len(script_ids)} script checks, {len(no)} answered no" + (f" ({', '.join(no)})" if no else "")
          + (f"; {len(out['to_answer'])} check(s) for you to answer: {', '.join(c['id'] for c in out['to_answer'])}"
             if out["to_answer"] else ""))


if __name__ == "__main__":
    main()
