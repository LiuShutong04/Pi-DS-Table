"""Restricted arithmetic and statistical functions. No arbitrary code evaluation."""
import ast, json, math, statistics as st, operator as op, sys
def seq(a):return a[0] if len(a)==1 and isinstance(a[0],list) else a
FUN={'min':min,'max':max,'abs':abs,'sqrt':math.sqrt,'corr':st.correlation,
     'slope':lambda x,y:st.linear_regression(x,y).slope}
for f in ('mean','stdev','median','pstdev','sum'):
    FUN[f]=lambda *a,f=f:(sum if f=='sum' else getattr(st,f))(seq(a))
OPS={ast.Add:op.add,ast.Sub:op.sub,ast.Mult:op.mul,ast.Div:op.truediv,ast.Pow:op.pow,
     ast.Lt:op.lt,ast.Gt:op.gt,ast.LtE:op.le,ast.GtE:op.ge,ast.Eq:op.eq,ast.NotEq:op.ne}
def compile_expr(expr,env):
    if type(expr)!=str or not 0<len(expr)<1800:raise ValueError("公式为空或过长")
    expr=expr.strip().removeprefix('=').strip().replace('^','**')
    tree=ast.parse(expr,mode='eval')
    if len(list(ast.walk(tree)))>450:raise ValueError("公式过长")
    refs={n.id for n in ast.walk(tree) if isinstance(n,ast.Name) and n.id not in FUN}
    if not refs<=env.keys():raise ValueError("检查未读取或不存在的单元格 "+str(sorted(refs-env.keys()))[:80])
    def num(v):
        if type(v) not in (int,float,bool) or not math.isfinite(v) or abs(v)>1e18:raise ValueError("非数值或超限")
        return float(v)
    def get(n):
        if isinstance(n,ast.Name) and n.id in env:return num(env[n.id])
        if isinstance(n,ast.Constant) and type(n.value) in (int,float):return num(n.value)
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,(ast.UAdd,ast.USub)):
            return num(get(n.operand))*(-1 if isinstance(n.op,ast.USub) else 1)
        if isinstance(n,ast.BinOp) and type(n.op) in OPS:
            a,b=num(get(n.left)),num(get(n.right))
            if isinstance(n.op,ast.Pow) and abs(b)>50:raise ValueError("指数超限")
            return num(OPS[type(n.op)](a,b))
        if isinstance(n,ast.Compare) and len(n.ops)==1 and type(n.ops[0]) in OPS:
            return OPS[type(n.ops[0])](num(get(n.left)),num(get(n.comparators[0])))
        if isinstance(n,ast.IfExp):return get(n.body if num(get(n.test)) else n.orelse)
        if isinstance(n,ast.List):return [num(get(z)) for z in n.elts]
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in FUN and not n.keywords:
            return num(FUN[n.func.id](*[get(z) for z in n.args]))
        raise ValueError("请遵守公式语法")
    return num(get(tree.body)),sorted(refs)

if __name__ == "__main__":
    try:
        q = json.load(sys.stdin)
        value, cells = compile_expr(q["f"], q["v"])
        print(json.dumps([value, cells], allow_nan=False))
    except Exception:
        sys.exit(2)
