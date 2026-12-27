# -*- coding: utf-8 -*-
"""
Hardened AST Architecture Gate for Real Estate Module
Prevents direct writes to JournalEntry, JournalEntryLine, and StockMovement
outside the unified governance gateways (AccountingGateway / MovementService).
"""
import ast
from pathlib import Path


FORBIDDEN_MODELS = {'JournalEntry', 'JournalEntryLine', 'StockMovement'}
FORBIDDEN_MANAGER_METHODS = {'create', 'bulk_create', 'get_or_create', 'update_or_create'}
EXCLUDED_PARTS = {'migrations', 'tests', '__pycache__'}


def _get_target_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_forbidden_call(node: ast.Call) -> str | None:
    func = node.func

    # 1. Direct constructor call: JournalEntry(...), models.StockMovement(...)
    target = _get_target_name(func)
    if target in FORBIDDEN_MODELS:
        return f"direct constructor call {target}(...)"

    # 2. Manager write call: JournalEntry.objects.create(...), StockMovement.objects.bulk_create(...)
    if isinstance(func, ast.Attribute) and func.attr in FORBIDDEN_MANAGER_METHODS:
        owner = func.value
        if isinstance(owner, ast.Attribute) and owner.attr == 'objects':
            model_name = _get_target_name(owner.value)
            if model_name in FORBIDDEN_MODELS:
                return f"{model_name}.objects.{func.attr}(...)"

    return None


def test_real_estate_has_no_direct_journal_or_stock_movement_writes():
    repo_root = Path(__file__).resolve().parents[2]
    real_estate_dir = repo_root / 'real_estate'
    violations = []

    for py_file in sorted(real_estate_dir.rglob('*.py')):
        rel_parts = set(py_file.relative_to(real_estate_dir).parts)
        if rel_parts & EXCLUDED_PARTS:
            continue

        source = py_file.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                reason = _is_forbidden_call(node)
                if reason:
                    rel_path = py_file.relative_to(repo_root)
                    violations.append(f"{rel_path}:{node.lineno} -> {reason}")

    assert violations == [], (
        "Direct JournalEntry / StockMovement writes detected inside real_estate/ "
        "(must use AccountingGateway / MovementService):\n" + "\n".join(violations)
    )
