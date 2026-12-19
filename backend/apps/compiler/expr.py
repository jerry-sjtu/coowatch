import ast

from apps.studio.design import parse_expression

WEAROS_EXPR_VARS = {
    "battery_pct": "[BATTERY_PERCENT]",
    "steps": "[STEP_COUNT]",
    "heart_rate": "[HEART_RATE]",
    "calories": "[STEP_PERCENT]",
    "weather_temp": "[WEATHER.TEMPERATURE]",
    "hour": "[HOUR_0_23]",
    "minute": "[MINUTE]",
    "second": "[SECOND]",
    "day": "[DAY_OF_MONTH]",
}


def extract_expression_variables(expr: str) -> set[str]:
    tree = parse_expression(expr)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
    return names


def _format_wff_number(value: float) -> str:
    fval = float(value)
    if fval.is_integer():
        return str(int(fval))
    return f"{fval:g}"


def _format_mc_float(value: float) -> str:
    fval = float(value)
    if fval.is_integer():
        return f"{int(fval)}.0"
    return f"{fval:g}"


def _is_nonzero_const(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return float(node.value) != 0.0
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _is_nonzero_const(node.operand)
    return False


def compile_expression_wearos(
    expr: str,
    *,
    fallback: str = "battery_pct",
    layer_id: str = "",
    warnings: list[str] | None = None,
) -> str:
    tree = parse_expression(expr)
    warned_bb = False
    warned_cal = False

    def emit(node: ast.AST) -> str:
        nonlocal warned_bb, warned_cal
        if isinstance(node, ast.Constant):
            return _format_wff_number(node.value)
        if isinstance(node, ast.Name):
            name = node.id
            if name == "body_battery":
                fb = fallback or "none"
                if warnings is not None and not warned_bb:
                    warnings.append(
                        f"Layer '{layer_id}': expression variable 'body_battery' is unsupported natively on Wear OS WFF; degraded to fallback '{fb}'"
                    )
                    warned_bb = True
                return WEAROS_EXPR_VARS.get(fb, "0")
            if name == "calories" and warnings is not None and not warned_cal:
                warnings.append(
                    f"Layer '{layer_id}': expression variable 'calories' approximated via Wear OS [STEP_PERCENT]"
                )
                warned_cal = True
            return WEAROS_EXPR_VARS.get(name, "0")
        if isinstance(node, ast.UnaryOp):
            inner = emit(node.operand)
            return f"+({inner})" if isinstance(node.op, ast.UAdd) else f"-({inner})"
        if isinstance(node, ast.BinOp):
            left = emit(node.left)
            right = emit(node.right)
            if isinstance(node.op, ast.Add):
                return f"({left} + {right})"
            if isinstance(node.op, ast.Sub):
                return f"({left} - {right})"
            if isinstance(node.op, ast.Mult):
                return f"({left} * {right})"
            if isinstance(node.op, ast.Div):
                if _is_nonzero_const(node.right):
                    return f"({left} / {right})"
                return f"(({right}) == 0 ? 0 : ({left}) / ({right}))"
            if isinstance(node.op, ast.Mod):
                if _is_nonzero_const(node.right):
                    return f"({left} % {right})"
                return f"(({right}) == 0 ? 0 : ({left}) % ({right}))"
        if isinstance(node, ast.Call):
            fname = node.func.id
            args = [emit(arg) for arg in node.args]
            if fname == "min":
                return f"(({args[0]}) < ({args[1]}) ? ({args[0]}) : ({args[1]}))"
            if fname == "max":
                return f"(({args[0]}) > ({args[1]}) ? ({args[0]}) : ({args[1]}))"
            return f"{fname}({', '.join(args)})"
        raise ValueError("Unsupported AST node")

    return emit(tree.body)


def compile_expression_garmin(
    expr: str,
    *,
    fallback: str = "battery_pct",
    layer_id: str = "",
    warnings: list[str] | None = None,
) -> tuple[str, set[str]]:
    tree = parse_expression(expr)
    used_vars: set[str] = set()
    warned_bb = False
    warned_wx = False
    fb_sym = f":{fallback}" if fallback and fallback != "none" else "null"

    def emit(node: ast.AST) -> str:
        nonlocal warned_bb, warned_wx
        if isinstance(node, ast.Constant):
            return _format_mc_float(node.value)
        if isinstance(node, ast.Name):
            name = node.id
            used_vars.add(name)
            if name == "body_battery":
                if warnings is not None and not warned_bb:
                    warnings.append(
                        f"Metric '{layer_id}' expression uses 'body_battery' via SensorHistory.getBodyBatteryHistory() with fallback '{fallback or 'battery_pct'}'."
                    )
                    warned_bb = True
                return f"_readExprVar(:{name}, {fb_sym if fb_sym != 'null' else ':battery_pct'})"
            if name == "weather_temp":
                if warnings is not None and not warned_wx:
                    warnings.append(
                        f"Metric '{layer_id}' expression uses 'weather_temp' via Toybox.Weather runtime guard and fallback when unavailable."
                    )
                    warned_wx = True
                return f"_readExprVar(:{name}, {fb_sym})"
            return f"_readExprVar(:{name}, null)"
        if isinstance(node, ast.UnaryOp):
            inner = emit(node.operand)
            return f"({inner})" if isinstance(node.op, ast.UAdd) else f"(-({inner}).toFloat())"
        if isinstance(node, ast.BinOp):
            left = emit(node.left)
            right = emit(node.right)
            if isinstance(node.op, ast.Add):
                return f"(({left}).toFloat() + ({right}).toFloat())"
            if isinstance(node.op, ast.Sub):
                return f"(({left}).toFloat() - ({right}).toFloat())"
            if isinstance(node.op, ast.Mult):
                return f"(({left}).toFloat() * ({right}).toFloat())"
            if isinstance(node.op, ast.Div):
                return f"_safeDiv({left}, {right})"
            if isinstance(node.op, ast.Mod):
                return f"_safeMod({left}, {right})"
        if isinstance(node, ast.Call):
            fname = node.func.id
            args = [emit(arg) for arg in node.args]
            fn_map = {
                "min": "_exprMin",
                "max": "_exprMax",
                "clamp": "_exprClamp",
                "round": "_exprRound",
                "abs": "_exprAbs",
            }
            return f"{fn_map[fname]}({', '.join(args)})"
        raise ValueError("Unsupported AST node")

    return emit(tree.body), used_vars
