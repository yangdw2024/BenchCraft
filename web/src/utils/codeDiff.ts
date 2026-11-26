export interface DiffLine {
  type: 'equal' | 'add' | 'del';
  leftNum: number | null;
  rightNum: number | null;
  text: string;
}

export function computeLineDiff(leftText: string, rightText: string): DiffLine[] {
  const a = leftText.split(/\r?\n/);
  const b = rightText.split(/\r?\n/);
  const m = a.length;
  const n = b.length;

  // Guard against huge inputs while staying accurate for typical artifact files
  if (m * n > 250000) {
    const out: DiffLine[] = [];
    const maxLen = Math.max(m, n);
    for (let i = 0; i < maxLen; i++) {
      if (i < m && i < n && a[i] === b[i]) {
        out.push({ type: 'equal', leftNum: i + 1, rightNum: i + 1, text: a[i] });
      } else {
        if (i < m) out.push({ type: 'del', leftNum: i + 1, rightNum: null, text: a[i] });
        if (i < n) out.push({ type: 'add', leftNum: null, rightNum: i + 1, text: b[i] });
      }
    }
    return out;
  }

  const dp: Uint32Array[] = Array.from({ length: m + 1 }, () => new Uint32Array(n + 1));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const res: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      res.push({ type: 'equal', leftNum: i + 1, rightNum: j + 1, text: a[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      res.push({ type: 'del', leftNum: i + 1, rightNum: null, text: a[i] });
      i++;
    } else {
      res.push({ type: 'add', leftNum: null, rightNum: j + 1, text: b[j] });
      j++;
    }
  }
  while (i < m) {
    res.push({ type: 'del', leftNum: i + 1, rightNum: null, text: a[i] });
    i++;
  }
  while (j < n) {
    res.push({ type: 'add', leftNum: null, rightNum: j + 1, text: b[j] });
    j++;
  }
  return res;
}

export type TokenKind = 'comment' | 'string' | 'keyword' | 'number' | 'plain';

export interface HighlightToken {
  kind: TokenKind;
  text: string;
}

const TOKEN_RE =
  /(#.*$|\/\/.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b(?:def|class|return|import|from|as|if|elif|else|for|while|in|not|and|or|try|except|finally|with|async|await|raise|yield|lambda|None|True|False|function|const|let|var|interface|type|export|switch|case|break|continue|new|throw|catch|typeof|null|undefined|true|false|fn|pub|struct|impl|match)\b|\b\d+(?:\.\d+)?\b)/;

export function highlightCodeLine(line: string): HighlightToken[] {
  if (!line) return [{ kind: 'plain', text: '' }];
  const tokens: HighlightToken[] = [];
  let rest = line;
  while (rest.length > 0) {
    const m = TOKEN_RE.exec(rest);
    if (!m || m.index === undefined) {
      tokens.push({ kind: 'plain', text: rest });
      break;
    }
    if (m.index > 0) {
      tokens.push({ kind: 'plain', text: rest.slice(0, m.index) });
    }
    const tok = m[0];
    let kind: TokenKind = 'keyword';
    if (tok.startsWith('#') || tok.startsWith('//')) {
      kind = 'comment';
    } else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) {
      kind = 'string';
    } else if (/^\d/.test(tok)) {
      kind = 'number';
    }
    tokens.push({ kind, text: tok });
    rest = rest.slice(m.index + tok.length);
  }
  return tokens;
}

