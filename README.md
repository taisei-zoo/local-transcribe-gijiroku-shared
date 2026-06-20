# ローカル文字起こし・議事録ツール V4（共有フォルダー運用版）

`local-transcribe-gijiroku-shared` は、同一ネットワーク内の共有フォルダーをキューとして利用し、複数人から登録された文字起こし・文書抽出・ローカルLLM要約依頼を、サーバー側端末で順次処理する Python 製ツールです。

端末1台でGUIから直接処理する単体版は、[`local-transcribe-gijiroku`](https://github.com/taisei-zoo/local-transcribe-gijiroku) を参照してください。

## 技術構成

* 音声文字起こし：Whisper / faster-whisper
* 文書テキスト抽出：Python

  * Word（docx）：python-docx
  * Excel（xlsx）：openpyxl
  * PDF：pypdf
  * txt / md：Python標準処理
* ローカルLLM連携：LM Studio の OpenAI互換API
* サーバー側処理：共有フォルダー監視 + 子プロセス実行
* 利用者側GUI：Tkinter

ローカルLLMは、LM Studio上で動作するモデルを想定しています。
サンプル設定では、以下のようなモデル候補を想定しています。

* GPT-OSS 20B
* Gemma 4 E4B
* Gemma 4 12B
* Gemma 4 26B
* Gemma 3 12B

実際に使用するモデルIDやLM StudioのURLは、`config.sample.json` を `config.json` にコピーしたうえで、利用環境に合わせて変更してください。

## V3との違い

| 区分     | V3              | V4                                 |
| ------ | --------------- | ---------------------------------- |
| 利用形態   | 端末1台で直接実行       | 共有フォルダーへ依頼登録                       |
| 主な利用者  | 処理担当者本人         | 複数の利用者                             |
| 処理開始   | GUIでファイル選択して即実行 | `_UPLOAD_DONE.txt` のある依頼をworkerが処理 |
| キュー処理  | なし              | あり                                 |
| 二重起動防止 | なし              | `server.lock`                      |
| 成果物整理  | GUI利用者向け        | 完了/失敗/処理中フォルダーで管理                  |

## ファイル構成

```text
local-transcribe-gijiroku-shared/
├─ user_submit_gui.py                  # 利用者側の依頼登録GUI
├─ shared_folder_queue_worker.py        # サーバー側の親worker
├─ meeting_job_runner.py                # 1会議フォルダー単位の子プロセス処理
├─ whisper_transcribe_core.py           # Whisper共通処理
├─ document_text_extract_core.py        # Word/Excel/PDF/txt抽出処理
├─ local_llm_postprocess_core.py        # LM Studio後処理
├─ prompts.py                           # 生成タイプ別プロンプト
├─ lmstudio_client.py                   # LM Studio通信
├─ config.sample.json                   # 設定サンプル
├─ requirements.txt                     # 必要ライブラリ
├─ run_shared_folder_worker.bat         # サーバーworker起動bat
├─ run_user_submit_gui.bat              # 利用者側GUI起動bat
└─ 固有名詞テンプレート/                # 固有名詞テンプレート例
```

## 共有フォルダー構成

`config.json` の `base_dir` 配下に、以下のフォルダーを使用します。

```text
C:\LocalTranscribeShare
├─ 文字起こし依頼
├─ 文字起こし処理中
├─ 文字起こし完了
├─ 文字起こし失敗
└─ _status
   ├─ server.lock
   ├─ 現在処理中.txt
   ├─ キュー状況.txt
   └─ 処理ログ.txt
```

実運用では、`base_dir` に共有フォルダーのパスを指定します。

## 処理の流れ

1. 利用者が `user_submit_gui.py` または利用者側EXEを起動する。
2. 会議名・案件名、音声/txt/Word/Excel/PDF、固有名詞、生成タイプ、AIへの指示を登録する。
3. 共有フォルダーの `文字起こし依頼` に会議フォルダーが作成される。
4. ファイルコピー完了後、最後に `_UPLOAD_DONE.txt` が作成される。
5. サーバー側で `shared_folder_queue_worker.py` が起動する。
6. `_UPLOAD_DONE.txt` のある依頼を古い順に1件ずつ処理する。
7. 処理中フォルダーへ移動し、`meeting_job_runner.py` を子プロセスとして実行する。
8. 成功時は `文字起こし完了/YYYYMMDD/`、失敗時は `文字起こし失敗/YYYYMMDD/` へ移動する。

## 対応入力

* 音声/動画: wav, mp3, m4a, aac, flac, ogg, mp4, webm
* テキスト: txt, md
* Word: docx
* Excel: xlsx
* PDF: テキストPDF

PDFはOCRを行いません。スキャンPDFや画像PDFは、十分な文字を抽出できない場合があります。

## 生成タイプ

### 要点要約（長）

会議内容・資料内容の要点を取りこぼさず、論点ごとに詳しく整理します。

### 議事録

自治体内部会議の議事録たたき台を生成します。
会議概要、議題、説明・報告、主な意見・質疑、決定事項、保留事項、ToDoを整理します。

### 汎用要約（自由指示）

議事録以外の用途向けです。
ユーザーがAIへの指示を自由に編集し、既存議事録、相談記録、資料群などを要約・整理できます。

## 主な出力

成功時は、完了フォルダー直下にユーザー向け成果物を残し、内部処理に使ったファイルは `作成に使用したファイル` フォルダーへ整理します。

```text
文字起こし完了/YYYYMMDD/案件名_日時/
├─ 文字起こし結果（全体）.txt
├─ 要点要約（長）.txt
├─ 議事録.txt
├─ 汎用要約.txt
└─ 作成に使用したファイル/
   ├─ 抽出テキスト/
   ├─ 要約入力テキスト.txt
   ├─ 使用したAIへの指示.txt
   ├─ 文字抽出できなかったファイル.json
   ├─ 処理結果.json
   └─ *_segments.csv
```

## セットアップ

```powershell
python -m venv .venv
.\.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
copy config.sample.json config.json
```

`config.json` の `base_dir` を実際の共有フォルダーに合わせて変更してください。

例：

```json
{
  "base_dir": "\\\\fileserver\\share\\文字起こし"
}
```

## LM Studio

LM Studioでモデルをロードし、Local Serverを起動してください。

初期値は以下を想定しています。

```json
{
  "lmstudio_base_url": "http://localhost:1234/v1",
  "lmstudio_model_label": "gemma-4-12b"
}
```

`lmstudio_model_id` を指定すると、モデルIDを明示できます。

## サーバー側workerの実行

```powershell
python shared_folder_queue_worker.py
```

または、

```powershell
run_shared_folder_worker.bat
```

定期実行する場合は、Windowsタスクスケジューラで `run_shared_folder_worker.bat` を30分ごとなどに実行してください。

推奨設定：

* 「ユーザーがログオンしているかどうかにかかわらず実行する」
* 「最上位の特権で実行する」
* 「既に実行中の場合」は並列実行でも可
* `server.lock` により二重処理を防止
* 「既存のインスタンスを停止する」は選ばない

## 利用者側GUIの実行

Python環境がある端末では、以下で利用者側GUIを起動できます。

```powershell
python user_submit_gui.py
```

または、

```powershell
run_user_submit_gui.bat
```

GUIでは以下を登録します。

* 会議名・案件名
* 音声/txt/Word/Excel/PDF
* 固有名詞
* 固有名詞テンプレート
* 生成タイプ
* AIへの指示

登録時、会議フォルダーに `AIへの指示.txt` と `依頼情報.json` を保存し、最後に `_UPLOAD_DONE.txt` を作成します。

## 利用者側ツール（EXE版）

Python環境を用意しなくても依頼登録できるように、利用者側の実行ファイルは GitHub Releases で配布します。

Release に添付されている以下のZIPをダウンロードしてください。

```text
local-transcribe-gijiroku-shared_user_tool_v1.zip
```

ZIPには、利用者側PCへ配布する依頼登録ツール一式が含まれています。

```text
文字起こし依頼登録ツール.exe
config.sample.json
prompts.py
README_利用者側配布.md
固有名詞テンプレート/
```

`文字起こし依頼登録ツール.exe` には、ビルド時点の `prompts.py` 相当の処理が梱包されています。
そのため、Release ZIP内の `prompts.py` は、主にプロンプト内容の確認・参考用として同梱しています。

初回利用時は、`config.sample.json` を `config.json` にコピーし、`base_dir` を実際の共有フォルダーに変更してください。

例：

```json
{
  "base_dir": "\\\\fileserver\\share\\文字起こし"
}
```

利用者側ツールは、Whisper文字起こしやLM Studio要約を実行しません。
会議名、対象ファイル、固有名詞、生成タイプ、AIへの指示を共有フォルダーへ登録し、最後に `_UPLOAD_DONE.txt` を作成する依頼登録専用ツールです。

サーバー側の文字起こし、文書抽出、ローカルLLM要約は、`shared_folder_queue_worker.py` と `meeting_job_runner.py` が担当します。

## 固有名詞テンプレート

利用者側GUIでは、`config.json` の `terms_template_dir` で指定したフォルダー内の `*.txt` を読み込み、プルダウンに表示します。

```json
{
  "terms_template_dir": "固有名詞テンプレート"
}
```

空または相対パスの場合は、EXE/py と同じ階層からの相対パスとして扱います。
共有フォルダーを直接指定する場合は、UNCパスも指定できます。

テンプレートtxtは1行1語で作成します。

## プロンプトを変更する場合

生成タイプごとの標準プロンプトは `prompts.py` に定義されています。

Python版の利用者側GUIを使う場合は、`prompts.py` を変更することで、次回起動時に変更内容が反映されます。

一方、Releaseで配布している `文字起こし依頼登録ツール.exe` は、ビルド時点の `prompts.py` を内部に梱包しています。
そのため、`prompts.py` を変更しただけでは、既存のEXEには反映されません。

プロンプトを変更してEXE版にも反映したい場合は、利用者側EXEを再ビルドし、新しいZIPをGitHub Releasesに添付してください。

例：

```text
prompts.py を修正
↓
文字起こし依頼登録ツール.exe を再ビルド
↓
local-transcribe-gijiroku-shared_user_tool_v2.zip などとして再配布
```

なお、利用者がGUI上で「AIへの指示」を直接編集した場合、その内容は依頼フォルダー内の `AIへの指示.txt` として保存され、その依頼に対してのみ使用されます。

## GitHub Release

初回公開版では、利用者側配布用ZIPを Release に添付します。

```text
Tag:
v1

Release title:
v1 初回公開

添付ファイル:
local-transcribe-gijiroku-shared_user_tool_v1.zip
```

Release本文の例：

```markdown
## v1 初回公開

共有フォルダー運用版の初回公開です。

### 利用者側配布物

`local-transcribe-gijiroku-shared_user_tool_v1.zip` には、利用者側PCへ配布する依頼登録ツール一式を含みます。

含まれるもの：

・文字起こし依頼登録ツール.exe  
・config.sample.json  
・prompts.py  
・README_利用者側配布.md  
・固有名詞テンプレート  

初回利用時は、`config.sample.json` を `config.json` にコピーし、`base_dir` を実際の共有フォルダーに変更してください。

利用者側ツールは依頼登録専用です。Whisper文字起こし、文書抽出、ローカルLLM要約はサーバー側で実行します。

### prompts.py について

`文字起こし依頼登録ツール.exe` には、ビルド時点の `prompts.py` 相当の処理を梱包しています。

そのため、ZIP内の `prompts.py` は主にプロンプト内容の確認・参考用です。  
通常利用では、`文字起こし依頼登録ツール.exe` と `config.json` があれば依頼登録できます。

標準プロンプトを変更してEXE版に反映したい場合は、`prompts.py` を修正したうえで、利用者側EXEを再ビルドし、新しいZIPとして再配布してください。
```

## GitHub公開時の注意

以下はリポジトリ本体に含めないでください。

* `config.json`
* 実際の音声ファイル
* 実際の議事録・要約結果
* 参加者名・肩書・内部情報入りの固有名詞ファイル
* 実在の共有フォルダーパス
* APIキー、トークン、パスワード
* `.venv/`
* `__pycache__/`
* `*.exe`

利用者側のEXEや配布用ZIPは、リポジトリ本体に直接コミットせず、GitHub Releases に添付してください。

## 注意事項

* 本ツールはOCRを行いません。
* スキャンPDFや画像PDFは要約対象から除外される場合があります。
* 2時間超の音声や大量資料は、LM Studio側のコンテキスト長、RAM/VRAM、timeoutに依存します。
* 現時点では本格的な「分割要約→統合要約」は未実装です。
* 機密情報を扱う場合は、利用するLLM、モデル、実行環境、保存先の運用ルールを確認してください。

## License

MIT License