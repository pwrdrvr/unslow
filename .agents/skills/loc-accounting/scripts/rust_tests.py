"""Find Rust test-only items and out-of-line modules without expanding macros."""

import os
from collections import defaultdict
from pathlib import PurePosixPath

import tree_sitter_rust
from tree_sitter import Language, Parser

RUST = Language(tree_sitter_rust.language())
COMMENTS = {"line_comment", "block_comment"}


def cfg_value(tokens, testing):
    """Evaluate a cfg predicate with unrelated build choices left unknown."""
    if len(tokens) == 1 and tokens[0].text in (b"test", b"fuzzing"):
        return testing
    if len(tokens) != 2 or tokens[1].type != "token_tree":
        return None
    op = tokens[0].text
    values = []
    group = []
    for child in tokens[1].children[1:-1]:
        if child.type == ",":
            values.append(cfg_value(group, testing))
            group = []
        elif child.type not in COMMENTS:
            group.append(child)
    if group:
        values.append(cfg_value(group, testing))
    if op == b"not" and len(values) == 1 and values[0] is not None:
        return not values[0]
    if op == b"all":
        return False if False in values else None if None in values else True
    if op == b"any":
        return True if True in values else None if None in values else False
    return None


def test_attribute(attr):
    name = attr.named_children[0].text
    if name.split(b"::")[-1] == b"test":
        return True
    args = attr.child_by_field_name("arguments")
    if name == b"cfg" and args:
        tokens = [c for c in args.named_children if c.type not in COMMENTS]
        return cfg_value(tokens, False) is False and cfg_value(tokens, None) is not False
    return False


def split_rust(root, paths, dedicated):
    """Return whole test files and masked bytes for mixed product files."""
    parser = Parser(RUST)
    tests = set(dedicated)
    parents = defaultdict(set)
    spans = defaultdict(list)
    declarations = []
    warnings = []

    seen = set()

    def inspect_file(path, explicit=False):
        if path in seen:
            return
        seen.add(path)
        source = (root / path).read_bytes()
        file = PurePosixPath(path)
        module_dir = (
            file.parent if explicit or file.stem in {"lib", "main", "mod"} else file.with_suffix("")
        )

        def visit(parent, directory, offset=0, test_scope=False, enclosing=None):
            children = parent.named_children
            for child in children:
                if child.type == "inner_attribute_item" and test_attribute(child.named_children[0]):
                    if parent.type == "source_file" and not offset:
                        tests.add(path)
                    else:
                        spans[path].append(
                            enclosing or (offset + parent.start_byte, offset + parent.end_byte)
                        )
                    test_scope = True

            attrs = []
            for node in children:
                if node.type in COMMENTS:
                    continue
                if node.type == "attribute_item":
                    attrs.append(node)
                    continue
                attributes = [a.named_children[0] for a in attrs]
                gated = any(test_attribute(a) for a in attributes)
                macro = (
                    node.child_by_field_name("macro") if node.type == "macro_invocation" else None
                )
                # Tokio defines this wrapper as #[cfg(all(loom, test))].
                if macro and macro.text == b"cfg_not_has_const_mutex_new":
                    gated = True
                first = attrs[0] if attrs else node
                span = (offset + first.start_byte, offset + node.end_byte)
                if gated and not test_scope:
                    spans[path].append(span)
                attrs = []
                restricted = gated or test_scope

                if node.type == "mod_item":
                    name = node.child_by_field_name("name").text.decode()
                    body = node.child_by_field_name("body")
                    override = None
                    for attr in attributes:
                        if attr.named_children[0].text == b"path":
                            base = (
                                file.parent if not body and directory == module_dir else directory
                            )
                            override = base / attr.child_by_field_name("value").text.decode()[1:-1]
                    if body:
                        visit(body, override or directory / name, offset, restricted, span)
                        continue
                    targets = (
                        [override]
                        if override
                        else [directory / (name + ".rs"), directory / name / "mod.rs"]
                    )
                    for target in targets:
                        target = os.path.normpath(target)
                        if target in paths:
                            parents[target].add((path, restricted))
                            if not restricted:
                                declarations.append((path, target, span))
                            inspect_file(target, explicit=bool(override))
                            break
                    else:
                        if restricted:
                            warnings.append(f"{path}: unresolved test module {name}")
                elif macro and macro.text.startswith(b"cfg_"):
                    # Tokio wraps item lists in cfg_rt! etc. Parse their contents
                    # as items, leaving macro definitions and quote! templates alone.
                    tree = node.named_children[-1]
                    inner = parser.parse(tree.text[1:-1]).root_node
                    visit(inner, directory, offset + tree.start_byte + 1, restricted)
                elif (
                    node.type not in {"macro_definition", "macro_invocation", "token_tree"}
                    and node.named_child_count
                    and (b"#" in node.text or b"cfg_" in node.text)
                ):
                    visit(node, directory, offset, restricted)

        tree = parser.parse(source).root_node
        if tree.has_error:
            warnings.append(f"{path}: Rust parse incomplete")
        visit(tree, module_dir)

    # Start with crate roots so #[path] establishes the child's module directory.
    for path in sorted(paths, key=lambda p: (not p.endswith(("/lib.rs", "/main.rs")), p)):
        inspect_file(path)

    # Propagate through test-only parents. A shared module stays in product.
    while True:
        extra = {
            child
            for child, refs in parents.items()
            if all(gated or parent in tests for parent, gated in refs)
        }
        if extra <= tests:
            break
        tests.update(extra)

    # Rayon also uses plain `mod test;` with #![cfg(test)] in the child.
    for path, target, span in declarations:
        if target in tests:
            spans[path].append(span)
    masked = {}
    for path in spans.keys() - tests:
        copy = bytearray((root / path).read_bytes())
        for start, end in spans[path]:
            copy[start:end] = b" " * (end - start)
        masked[path] = bytes(copy)
    return tests, masked, warnings
