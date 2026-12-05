# maskmap

顧客固有の値（IP アドレス、ホスト名、顧客名、拠点名、SSID、ドメイン、MAC アドレス、PSK や RADIUS の鍵などの秘密）を、
**構造を保ったまま偽の値に置き換え**（mask）、AI の成果物を**本物の値に戻す**（unmask）CLI ツールです。

本物の値を会社の外の AI（ローカル LLM など）に渡さずに、設計や設定の相談をするために使います。

- 置き換えは毎回同じ結果になります。案件ごとの辞書（対応表）に記録し、一度決めた対応は変えません。
- プライベートアドレスはサブネットの関係を保って写すので、AI は置き換え後の値のままサブネットの計算などができます。
- AI が計算して作った新しいアドレス（例：新しい VLAN のアドレス）も、本物に戻せます。

> **辞書（`maskmap.json`）には本物の値が入ります。** 案件フォルダ（会社の境界の中）に置き、外部に持ち出さないでください。
> 外に渡してよいのは、mask 後のファイルと `export-hashes` の出力だけです。

## Usage

案件の作業ディレクトリに移動して実行します。辞書は作業ディレクトリの `maskmap.json` です（`-d` で変更できます）。

### 1. 辞書を作る

```powershell
cd C:\work\案件A
maskmap init --project 案件A
maskmap detect config.txt 設計書.docx 一覧.xlsx   # ルールで候補を検出（未レビューとして追加）
maskmap list --status candidate                  # 候補を確認
maskmap mark approved 値1 値2                    # 置き換える
maskmap mark public cisco.com                    # 公開の値（置き換えない）
maskmap mark rejected 値3                        # 対象外
maskmap mark approved --all-pending              # 残りをまとめて承認
maskmap add customer 架空商事 --variant 架空 --variant KKS   # Copilot で見つけた名前などを手で追加
maskmap add site 東京本社
maskmap add prefix 203.0.113.0/28               # 顧客のグローバルプレフィックス
maskmap allow 198.51.100.10                      # 公開のアドレスとして警告しない
```

- 未レビューの候補が残っていると、置き換えは実行されません。
- 名前の類（顧客名、拠点名など）はルールでは見つけにくいので、Copilot で抽出した結果を `add` で追加してください。
- 略称や表記の揺れは `--variant` で同じ項目に登録します（全角と半角、大文字と小文字は自動で吸収します）。

`add` の種類（KIND）

| KIND | 例 | 偽の値の形 |
|---|---|---|
| `customer` / `site` / `ssid` / `hostname` / `username` / `other` | 顧客名、拠点名 | `CUSTOMER-Q2A` |
| `domain` | `example.co.jp` | `corp-q2a.example` |
| `secret` / `community` / `serial` | PSK、RADIUS の鍵、SNMP community、シリアル | 同じ長さ・同じ文字の種類 |
| `prefix` | `203.0.113.0/28` | 文書用の範囲の同じ長さのプレフィックス |

### 2. ファイルを置き換える・戻す

```powershell
maskmap mask 設計書.docx            # → 設計書.masked.docx（.xlsx / .pptx も同様）
maskmap mask 仕様.pdf               # → 仕様.masked.txt（PDF は文字だけを取り出す）
maskmap mask config.txt -o config.masked.txt
maskmap unmask 回答.docx            # → 回答.restored.docx
maskmap unmask 回答.txt -o 回答.restored.txt
```

### 3. チャットの文を置き換える・戻す（クリップボード）

```powershell
maskmap clip-mask      # コピーした文を置き換え → そのまま AI のチャットに貼り付ける
maskmap clip-unmask    # AI の回答をコピー → 元に戻す → 貼り付ける
```

失敗したとき（未レビューの候補がある、別の案件の値が含まれているなど）は、クリップボードを変更しません。

### 4. 出口の関門用のハッシュの一覧

```powershell
maskmap export-hashes -o hashes.json ..\案件B\maskmap.json ..\案件C\maskmap.json
```

本物の値は含まず、鍵付きハッシュ（HMAC-SHA256）だけを書き出します。鍵は `~\.maskmap\hash.key` に作られます。
候補の少ない値（IP アドレスや会社名）は、鍵とハッシュがあれば総当たりで逆算できます。ハッシュの一覧にも鍵にも、本物の値と同じ注意を払ってください。

## 置き換えの規則

| 対象 | 規則 |
|---|---|
| プライベート IPv4 | /16 単位で、本物と重ならない偽のブロックに写します。下位 16 ビットは保つので、サブネットの関係とホスト部の位置（`.1` や `.254`）はそのまま残ります。`10.0.0.0/8` のような /16 より短い集約は置き換えません |
| 顧客のグローバル IPv4 | `prefix` で登録したものだけを置き換えます。登録していないものは置き換えずに警告します |
| マスク、ワイルドカード、特殊なアドレス | 置き換えません |
| MAC アドレス | OUI（前半）は残し、後半を置き換えます。表記の形式も保ちます |
| 秘密の値 | 長さと文字の種類を保ちます。`$9$` などのハッシュ方式の印は残し、16 進数は 16 進数のままにします |
| 名前の類 | `CUSTOMER-Q2A` のような値にします。`Q2` が案件ごとのタグで、別の案件の辞書で戻そうとすると止まります |

戻すとき、どのネットワークにも属さないアドレス（AI が新しく作ったものなど）は自動では戻さず、「戻せなかった値」として一覧にします。

## ファイル形式

| 形式 | 扱い |
|---|---|
| テキスト（設定ファイルなど） | UTF-8、Shift_JIS（cp932）、EUC-JP を自動で判定し、文字コードと改行コードを保ちます（`--encoding` で指定も可） |
| .docx .xlsx .pptx（.docm .xlsm .pptm も可） | 文字の部分だけを書き換え、ほかは 1 バイトも変えません。本文、表、ヘッダとフッタ、テキストボックス、コメント、ノート、変更履歴、シート名と数式、セルの値、グラフ、文書のプロパティ、代替テキスト、外部リンク先、埋め込まれた Office ファイルを処理します。1 つの値が書式の区切りをまたいでいても見つけられます |
| .pdf | 入力専用です。文字を取り出して `.masked.txt` に出力します |
| .doc .xls .ppt | 対応していません。新しい形式に保存し直してください |

置き換えできないもの（見つけたら警告します）：画像の中の文字、OLE オブジェクトや VBA マクロ、スキャンした PDF、IPv6 アドレス。

## 開発

```powershell
cd tools/maskmap
uv run pytest
```

テストのデータはすべて作り物です。実在の顧客データをこのリポジトリに置かないでください。
