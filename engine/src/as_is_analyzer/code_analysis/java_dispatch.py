"""Conservative source candidates for interface dispatch, separate from call sites."""
from collections import defaultdict
import re


class DispatchIndex:
    def __init__(self):
        self.parents = defaultdict(set)
        self.interfaces = set()
        self.signatures = defaultdict(list)
        self.contracts = {}

    def add_file(self, root, package):
        imports = {}
        for item in root.named_children:
            if item.type == "import_declaration":
                value = item.text.decode().removeprefix("import ").rstrip(";").strip()
                imports[value.split(".")[-1]] = value

        def qualify(value):
            if "." in value or value in {"int", "byte", "short", "long", "float", "boolean", "char", "double"}:
                return value
            if value in imports:
                return imports[value]
            if value in {"String", "Object", "Integer", "Long", "Boolean"}:
                return "java.lang." + value
            return f"{package}.{value}" if package else value

        self.qualify = qualify

    def add_class(self, node, owner):
        if node.type == "interface_declaration":
            self.interfaces.add(owner)
        for declaration in node.named_children:
            if declaration.type not in {"super_interfaces", "extends_interfaces", "superclass"}:
                continue
            for child in declaration.named_children:
                for parent in child.named_children if child.type == "type_list" else [child]:
                    name = parent.text.decode().split("<")[0]
                    self.parents[owner].add(self.qualify(name))

    def add_method(self, node, owner, method_id, name, modifiers):
        if node.type != "method_declaration" or re.search(r"\b(static|private)\b", modifiers):
            return
        types = []
        for param in node.child_by_field_name("parameters").named_children:
            if param.type == "receiver_parameter":
                continue
            kind = param.child_by_field_name("type")
            if not kind or param.child_by_field_name("dimensions"):
                return
            types.append(self.qualify(kind.text.decode()))
        signature = (name, tuple(types))
        if owner in self.interfaces:
            self.contracts[method_id] = owner, signature
        elif node.child_by_field_name("body") is not None:
            self.signatures[signature].append((owner, method_id))

    def candidates(self):
        by_contract = defaultdict(list)
        for owner, signature in self.contracts.values():
            for impl, method in self.signatures[signature]:
                seen = set()
                pending = [impl]
                while pending:
                    current = pending.pop()
                    if current not in seen:
                        seen.add(current)
                        pending.extend(self.parents.get(current, ()))
                if owner in seen:
                    by_contract[owner, signature].append(method)
        return {key: sorted(set(by_contract[value])) for key, value in self.contracts.items()
                if by_contract[value]}
