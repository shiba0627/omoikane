# vendor

アプリに同梱する外部部品。CDNは使わない。取得は開発時の一度だけ。

## HTMX

| 項目 | 内容 |
|---|---|
| 版 | 2.0.4 |
| 取得元 | https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js |
| 照合 | 公式リポジトリ `bigskysoftware/htmx` のタグ `v2.0.4` の `dist/htmx.min.js` と一致（SHA-256 e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447） |
| ライセンス | Zero-Clause BSD。`htmx-LICENSE`（同タグの `LICENSE`） |

## KaTeX

| 項目 | 内容 |
|---|---|
| 版 | 0.19.1（固定） |
| 取得元 | https://registry.npmjs.org/katex/-/katex-0.19.1.tgz（SHA-256 24da5a599eb2fcede2e270b99a6ff48bca816beecc95feeb84e8cccbd1bb34fd）の `dist/` |
| ライセンス | MIT。`katex/LICENSE` |
| 置いたもの | `katex/katex.min.js`、`katex/katex.min.css`、`katex/fonts/*.woff2`、`katex/LICENSE` |

加工：`katex.min.css` から、各`@font-face`の `woff` と `ttf` の指定を削除した（`woff2`だけ残した）。ブラウザは最初に対応した形式しか取得しないため、表示は変わらない。`woff`、`ttf`、`auto-render`は同梱していない。

元のSHA-256（加工前の `katex.min.css`）はtarball内の`dist/katex.min.css`を参照。同梱後のSHA-256：
- `katex.min.js` fa140498b8cfc8302cbe5e7cb1bdbc1f952bc38b3fa258ede09e73edbf9a74bc
- `katex.min.css`（加工後） 1a18155222e88777a8ad26099cca6bddb1a5173c3f8e6aecb7904002114c14e1

フォントについて：tarballにはフォント専用のライセンス文書がなく、全体は`LICENSE`（MIT）のもとで配布されている。フォントの出自（AMS、Computer Modern由来）は、利用者が必要に応じて確認すること。
