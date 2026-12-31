"""Spring source wiring by injection site. Runtime-generated targets stay explicit."""
from collections import defaultdict
from dataclasses import dataclass
import re


def _annotations(node):
    modifiers = next((n for n in node.named_children if n.type == "modifiers"), None)
    result = {}
    if modifiers:
        for item in modifiers.named_children:
            if item.type in {"annotation", "marker_annotation"}:
                name = item.child_by_field_name("name").text.decode().split(".")[-1]
                arguments = item.child_by_field_name("arguments")
                result[name] = arguments.text.decode() if arguments else ""
    return result


def _value(raw):
    match = re.fullmatch(r'\(\s*(?:(?:value|name)\s*=\s*)?"([^"]+)"\s*\)', raw)
    return match[1] if match else None


def matches_profile(expression, active):
    """Parse Spring profile expressions, rejecting mixed operators without parentheses."""
    tokens = re.findall(r"[^!&|()\s]+|[!&|()]", expression)
    tokens.reverse()

    def atom():
        token = tokens.pop()
        if token == "!":
            return not atom()
        if token == "(":
            result = group()
            if tokens.pop() != ")":
                raise ValueError
            return result
        if token in {")", "&", "|"}:
            raise ValueError
        return token in active

    def group():
        result = atom()
        operator = None
        while tokens and tokens[-1] != ")":
            current = tokens.pop()
            if current not in {"&", "|"} or operator and operator != current:
                raise ValueError
            operator = current
            right = atom()
            result = result and right if operator == "&" else result or right
        return result

    try:
        value = group()
        return None if tokens else value
    except (ValueError, IndexError, RecursionError):
        return None


def _enabled(annotations, active):
    if any(key.startswith("Conditional") for key in annotations):
        return None
    if "Profile" not in annotations:
        return True
    raw = annotations["Profile"]
    expressions = re.findall(r'"([^"]*)"', raw)
    if not expressions or active is None or "${" in raw:
        return None
    states = [matches_profile(expr, active or {"default"}) for expr in expressions]
    return None if None in states else any(states)


@dataclass(frozen=True)
class Bean:
    owner: str
    name: str
    qualifier: str | None
    primary: bool
    enabled: bool | None
    source: str
    line: int


class SpringIndex:
    def __init__(self, profiles):
        self.active = None if profiles is None else set(profiles)
        self.beans = defaultdict(list)
        self.injections = {}
        self.repositories = {}
        self.clients = {}
        self.bean_sources = {}
        self.factories = defaultdict(list)
        self.proxy_qualifiers = {}
        self.disabled = set()

    def add_class(self, node, owner, source, qualify):
        annotations = _annotations(node)
        body = node.child_by_field_name("body")
        if body is None:
            return
        enabled = _enabled(annotations, self.active)
        if enabled is False:
            self.disabled.add(owner)
        simple = owner.split(".")[-1]
        if node.type == "interface_declaration":
            if "FeignClient" in annotations:
                self.clients[owner] = annotations["FeignClient"]
            for child in node.named_children:
                if child.type == "extends_interfaces" and "NoRepositoryBean" not in annotations:
                    match = re.search(r'\b((?:[\w.]+\.)?JpaRepository)\s*<\s*([\w.]+)\s*,\s*([\w.]+)\s*>', child.text.decode())
                    if match and qualify(match[1]) == "org.springframework.data.jpa.repository.JpaRepository":
                        self.repositories[owner] = (qualify(match[2]), qualify(match[3]))
            if owner in self.clients or owner in self.repositories:
                self.bean_sources[owner] = (enabled, source, node.start_point.row + 1)
                self.proxy_qualifiers[owner] = _value(annotations.get("Qualifier", ""))
        modifiers = next((n.text.decode() for n in node.named_children if n.type == "modifiers"), "")
        concrete = node.type == "class_declaration" and not re.search(r"\babstract\b", modifiers)
        for annotation in ("Service", "Component", "Repository", "Controller", "RestController", "Configuration"):
            if annotation in annotations and concrete:
                name = _value(annotations[annotation]) or (simple if simple[:2].isupper() else simple[:1].lower() + simple[1:])
                self.beans[owner].append(Bean(owner, name, _value(annotations.get("Qualifier", "")),
                                              "Primary" in annotations, enabled, source, node.start_point.row + 1))
                break

        if "Configuration" in annotations or "Component" in annotations:
            for factory in body.named_children:
                if factory.type != "method_declaration":
                    continue
                meta = _annotations(factory)
                if "Bean" not in meta:
                    continue
                returns = factory.child_by_field_name("type")
                if not returns:
                    continue
                contract = qualify(returns.text.decode())
                bean_name = _value(meta["Bean"]) or factory.child_by_field_name("name").text.decode()
                body_node = factory.child_by_field_name("body")
                match = re.fullmatch(r"\{\s*return\s+new\s+([\w.]+)\s*\([^;]*\)\s*;\s*\}",
                                     body_node.text.decode() if body_node else "")
                implementation = qualify(match[1]) if match else contract
                states = (enabled, _enabled(meta, self.active))
                state = False if False in states else None if None in states or not match else True
                self.factories[contract].append(Bean(
                    implementation, bean_name, _value(meta.get("Qualifier", "")), "Primary" in meta,
                    state, source, factory.start_point.row + 1))
        constructors = [c for c in body.named_children if c.type == "constructor_declaration"]
        if len(constructors) > 1:
            constructors = [c for c in constructors if "Autowired" in _annotations(c)]
        bindings = {}
        if len(constructors) == 1:
            ctor = constructors[0]
            for param in ctor.child_by_field_name("parameters").named_children:
                name = param.child_by_field_name("name")
                if name is None:
                    continue
                arg = re.escape(name.text.decode())
                assignment = re.search(rf'\bthis\.(\w+)\s*=\s*{arg}\s*;', ctor.text.decode())
                if assignment:
                    bindings[assignment[1]] = param
        for member in body.named_children:
            if member.type != "field_declaration":
                continue
            kind = member.child_by_field_name("type")
            for variable in member.named_children:
                if variable.type != "variable_declarator" or not kind:
                    continue
                field = variable.child_by_field_name("name").text.decode()
                point = bindings.get(field, member)
                meta = _annotations(point)
                if point == member and not {"Autowired", "Inject"} & meta.keys():
                    continue
                declared = point.child_by_field_name("type")
                if declared is None or qualify(declared.text.decode()) != qualify(kind.text.decode()):
                    continue
                qualifier = _value(meta.get("Qualifier", ""))
                if qualifier and "${" in qualifier:
                    qualifier = None
                self.injections[owner, field] = {
                    "contract": qualify(kind.text.decode()), "qualifier": qualifier,
                    "dynamic_qualifier": "Qualifier" in meta and not qualifier,
                    "source": source, "line": point.start_point.row + 1,
                }

    def resolve(self, call, contract_method, methods, candidates):
        receiver = (call["receiver"] or "").removeprefix("this.")
        injection = self.injections.get((call["class"], receiver))
        if not injection:
            return None
        contract = injection["contract"]
        qualifier = injection["qualifier"]
        result = {**{k: call[k] for k in ("source_method", "source", "line", "column", "target_name")},
                  "receiver": receiver, "contract_method": contract_method, "contract": contract, "qualifier": qualifier,
                  "injection_source": injection["source"], "injection_line": injection["line"],
                  "evidence_status": "INFERRED"}
        if injection["dynamic_qualifier"]:
            return dict(result, resolution="UNKNOWN_QUALIFIER")
        if contract in self.bean_sources:
            proxy_tag = self.proxy_qualifiers[contract]
            enabled, source, line = self.bean_sources[contract]
            result.update(bean_source=source, bean_line=line)
            if enabled is not True:
                return dict(result, resolution="INACTIVE" if enabled is False else "UNKNOWN_PROFILE")
            if contract in self.clients:
                config = self.clients[contract]
                result["proxy_factory"] = "FeignClientFactoryBean"
                result["client_name"] = next(iter(re.findall(r'(?:name|value)\s*=\s*"([\w.-]+)"', config)), None)
                aliases = []
                for values in re.findall(r'qualifiers?\s*=\s*(\{[^}]*\}|"[^"]+")', config):
                    aliases.extend(re.findall(r'"([^"]+)"', values))
                name = re.search(r'contextId\s*=\s*"([^"]+)"', config) or re.search(
                    r'(?:name|value)\s*=\s*"([^"]+)"', config) or re.match(r'\(\s*"([^"]+)"', config)
                if name:
                    if not aliases:
                        aliases.append(name[1] + "FeignClient")
                    result["client_name"] = result["client_name"] or name[1]
                if qualifier and qualifier not in [contract, proxy_tag, *aliases]:
                    return dict(result, resolution="QUALIFIER_MISMATCH")
                if not contract_method:
                    return dict(result, resolution="UNRESOLVED_FEIGN_METHOD")
                return dict(result, resolution="FEIGN_PROXY", target_method=contract_method,
                            dynamic_uri=bool(contract_method and "URI " in contract_method),
                            endpoints=methods[contract_method]["endpoints"] if contract_method else [])
            entity, key = self.repositories[contract]
            repository = contract.split(".")[-1]
            if qualifier and qualifier not in {proxy_tag, repository[:1].lower() + repository[1:]}:
                return dict(result, resolution="QUALIFIER_MISMATCH")
            result["entity"] = entity
            result["id_type"] = key
            return dict(result, resolution="JPA_PROXY",
                        operation=call["target_name"], proxy_factory="JpaRepositoryFactory",
                        base_class="SimpleJpaRepository")

        if not contract_method or methods[contract_method]["qualified_class"] != contract:
            return None
        if contract_method not in candidates and contract not in self.beans and contract not in self.factories:
            return None
        options = candidates.get(contract_method, [contract_method])
        pairs = [(bean, method) for method in options
                 for bean in self.beans.get(methods[method]["qualified_class"], [])]
        for factory in self.factories[contract]:
            targets = [m for m in options if methods[m]["qualified_class"] == factory.owner]
            pairs.append((factory, targets[0] if len(targets) == 1 else None))
        if not pairs:
            return dict(result, resolution="NO_REGISTERED_BEAN", candidates=[])
        eligible = [(b, m) for b, m in pairs if b.enabled is not False
                    and (not qualifier or qualifier in {b.name, b.qualifier})]
        result["candidates"] = sorted(b.name for b, _ in eligible)
        if any(b.enabled is None for b, _ in eligible):
            return dict(result, resolution="UNKNOWN_CONDITION")
        if not eligible:
            return dict(result, resolution="NO_ACTIVE_BEAN")
        primary = [(b, m) for b, m in eligible if b.primary]
        choices = primary or eligible
        if len(choices) != 1:
            return dict(result, resolution="AMBIGUOUS")
        bean, target = choices[0]
        if not target:
            return dict(result, resolution="UNRESOLVED_FACTORY", bean=bean.name)
        return dict(result, resolution="SELECTED", bean=bean.name, implementation=bean.owner,
                    target_method=target, primary=bean.primary, bean_source=bean.source, bean_line=bean.line,
                    selection="PRIMARY" if primary and len(eligible) > 1 else "QUALIFIER" if qualifier else "UNIQUE")
