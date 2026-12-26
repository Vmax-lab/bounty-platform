"""Small, non-executable LaTeX subset for the self-contained paper preview."""
from html import escape
import re

NAMES = dict(zip(
    'alpha beta gamma delta epsilon varepsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega'.split(),
    'αβγδεϵζηθικλμνξπρστυφϕχψωΓΔΘΛΞΠΣΦΨΩ'))
OPS = dict(zip('sum prod int infty pm times cdot circ to rightarrow mapsto approx sim le leq ge geq neq in notin subset subseteq equiv propto nabla partial forall exists perp oplus otimes odot langle rangle lvert rvert vert lVert rVert Vert ldots cdots dots mid top div'.split(),
               '∑∏∫∞±×⋅∘→→↦≈∼≤≤≥≥≠∈∉⊂⊆≡∝∇∂∀∃⊥⊕⊗⊙⟨⟩|||‖‖‖…⋯…∣⊤÷'))
FUNCTIONS = 'min max argmin argmax sin cos tan atan log ln exp softmax det sup inf lim mean'.split()
FONTS = dict(mathbf='bold', mathcal='script', mathbb='double-struck', mathrm='normal', mathit='italic',
             operatorname='normal', text='normal', boldsymbol='bold', mathsf='sans-serif')
ACCENTS = dict(hat='^', widehat='^', tilde='~', widetilde='~', bar='¯', overline='¯', dot='˙', vec='→')
TOKEN = re.compile(r'\\[A-Za-z]+|\\.|[0-9]+(?:\.[0-9]+)?|\S')


class Formula:
    def __init__(self, value):
        if not isinstance(value, str) or not value.strip() or len(value) > 800:
            raise ValueError('公式为空或过长。')
        self.tokens = [t for t in TOKEN.findall(value) if t not in
                       (r'\,', r'\!', r'\;', r'\:', r'\ ', r'\quad', r'\qquad', r'\left', r'\right')]
        self.index = 0
        self.letters = set()

    def pop(self):
        if self.index >= len(self.tokens):
            raise ValueError('公式缺少参数。')
        self.index += 1
        return self.tokens[self.index - 1]

    def atom(self, depth):
        if depth > 24:
            raise ValueError('请简化公式嵌套。')
        tok = self.pop()
        if tok == '{':
            return self.row(depth + 1)
        if tok in ('}', '^', '_', '$', '#', '&', '%', '\\'):
            raise ValueError('请用无环境、无美元符号的 LaTeX。')
        if tok.startswith('\\'):
            name = tok[1:]
            if name in NAMES:
                tok = NAMES[name]
            elif name in OPS or name in ('|', '{', '}', '%', '_'):
                return '<mo>' + escape(OPS.get(name, '‖' if name == '|' else name)) + '</mo>'
            elif name in FUNCTIONS:
                return '<mi mathvariant="normal">' + name + '</mi>'
            elif name in ('frac', 'dfrac', 'tfrac'):
                return '<mfrac>' + self.atom(depth+1) + self.atom(depth+1) + '</mfrac>'
            elif name == 'sqrt':
                return '<msqrt>' + self.atom(depth+1) + '</msqrt>'
            elif name in FONTS:
                previous = self.letters.copy()
                inside = self.atom(depth+1)
                if name in ('text', 'operatorname', 'mathrm'):
                    self.letters = previous
                return '<mstyle mathvariant="' + FONTS[name] + '">' + inside + '</mstyle>'
            elif name in ACCENTS:
                return '<mover accent="true">' + self.atom(depth+1) + '<mo>' + ACCENTS[name] + '</mo></mover>'
            else:
                raise ValueError('公式含不支持的命令，请限制在常用代数符号。')
        if tok.isalpha():
            self.letters.add(tok)
            return '<mi>' + escape(tok) + '</mi>'
        tag = 'mn' if tok[0].isdigit() else 'mo'
        return f'<{tag}>{escape(tok)}</{tag}>'

    def row(self, depth=0):
        atoms = []
        while self.index < len(self.tokens) and self.tokens[self.index] != '}':
            base = self.atom(depth)
            scripts = {}
            while self.index < len(self.tokens) and self.tokens[self.index] in ('_', '^'):
                key = self.pop()
                if key in scripts:
                    raise ValueError('请合并重复上下标。')
                scripts[key] = self.atom(depth+1)
            if scripts:
                tag = 'msubsup' if len(scripts) == 2 else 'msub' if '_' in scripts else 'msup'
                base = f'<{tag}>' + base + scripts.get('_', '') + scripts.get('^', '') + f'</{tag}>'
            atoms.append(base)
        if depth:
            self.pop()
        elif self.index < len(self.tokens) or not atoms:
            raise ValueError('公式括号不配对。')
        return '<mrow>' + ''.join(atoms) + '</mrow>'


def mathml(value, display='inline'):
    return f'<math display="{display}">' + Formula(value).row() + '</math>'
