# AnoTerm リリース署名・配布フロー

## 署名鍵について

**一度でも配布した鍵は変更できない。** 鍵が変わったアプリは Android から別アプリとして
扱われ、上書き更新ができなくなる。作り直せるのは、まだ誰にも配っていない間だけ。

証明書の DN は **APK を入手した誰でも読める**。

```bash
apksigner verify --print-certs app-release.apk
# Signer #1 certificate DN: CN=..., OU=..., O=...
```

ここに本名を入れると、公開した瞬間から取り消せない。プロジェクト名や組織名にすること。

## リリースの出し方

版を上げる変更を main に入れてから出す。版を上げるときに書く物は 3 つ:
`app/build.gradle.kts` の `versionCode` と `versionName`、`CHANGELOG.md` の先頭の節、
`fastlane/metadata/android/en-US/changelogs/<versionCode>.txt`（アプリ一覧サイトが
「この版の変更点」として出す文。500 バイトまで。`ja-JP` にも置ける）。

出し方は 2 通りある。どちらも結果は**下書きのリリース**で、公開は自分で押す。

### A. 鍵のある端末で

```bash
python3 tools/release/release.py
```

main が出せる状態かを確かめ、一からビルドし、出来た APK を読み戻して確かめてから、
`gh` で下書きのリリースを作る。確かめるのは、版、v1・v2・v3 の署名、証明書が README の
指紋と一致すること、ビルドしたコミット、ホームディレクトリのパスが入っていないこと。
前のリリースの APK も `gh` で取ってきて、同じ証明書で、versionCode が上がっていることを
見る（上げ忘れると、Android もアプリ一覧サイトも更新と見なさない）。
どこかが合わなければ、何も公開せずに止まって理由を言う。

- 試すだけなら `--rehearse`。その場で作った使い捨ての鍵で同じ手順を通し、何も公開しない
- 本名やメールアドレスのように APK に入っていてはいけない語は、環境変数
  `ANOTERM_RELEASE_FORBID` にカンマ区切りで入れておくと一緒に探す。リポジトリには書かない
- `gh` が無ければ、APK とリリースの文を `build/release/` に置いて、手で作る手順を表示する

### B. GitHub 上で

Actions → Release → Run workflow で `draft` を選ぶ。ビルドと署名を GitHub のマシンで行い、
下書きのリリースを作る。`rehearsal` は、鍵なしで同じ流れを試す。

どちらも、まず使い捨ての鍵で予行演習をする。署名した APK を点検し、エミュレータ
（Android 7.0 と 14）で、前のリリースの上から更新として入れ、起動して、落ちないことを見る。
リリース用のビルドは難読化されていて、ほかにこれを起動する検査は無い。`draft` は、これが
全部通ったときだけ本物の鍵で署名する。Required reviewers を付けてある場合は、その時点で
実行のページに Review deployments が出るので、そこで承認する。エミュレータは起動に失敗する
ことがある。そのジョブだけが赤いときは、Re-run failed jobs でやり直せる。

初回だけ、鍵を GitHub に預ける。**預けるのは自分の手で行う。鍵やパスワードを、チャットや
AI エージェントに渡さない。**

1. リポジトリの Settings → Environments → New environment で `release` を作り
   （一覧にもう `release` があれば、それを開く）、2 つの制限を付ける
   - Deployment branches を「Selected branches and tags」にして、Add deployment branch or
     tag rule で `main`（Ref type は Branch）だけを加える。他のブランチのワークフローからは
     鍵を読めなくなる
   - Required reviewers に自分を入れる（Prevent self-review は付けない）。鍵を使うジョブは、
     自分が Approve を押すまで始まらない。このリポジトリに書き込める道具（AI エージェントを
     含む）がワークフローを書き換えても、押さない限り鍵には届かない。毎回 1 回押す手間は
     増えるが、付けておくことをすすめる
2. その環境の Environment secrets（Add environment secret）に 3 つ入れる
   - `ANOTERM_KEYSTORE_BASE64` — キーストアを base64 にした文字列
     （`base64 < ~/keys/anoterm-release-v2.jks` の出力）
   - `ANOTERM_STORE_PASSWORD` — キーストアのパスワード
   - `ANOTERM_KEY_PASSWORD` — 鍵のパスワード
3. 鍵の別名が `anoterm` でなければ、Environment variables に `ANOTERM_KEY_ALIAS` を入れる
4. 任意。本名やメールアドレスのように APK に入っていてはいけない語を、Environment secrets の
   `ANOTERM_RELEASE_FORBID` にカンマ区切りで入れておくと、署名後の点検で一緒に探す

`gh` があれば、鍵のある端末から、値を画面に出さずに入れられる（1 は先に済ませておく）:

```bash
base64 < ~/keys/anoterm-release-v2.jks | gh secret set ANOTERM_KEYSTORE_BASE64 --env release
gh secret set ANOTERM_STORE_PASSWORD --env release   # 値を聞かれる
gh secret set ANOTERM_KEY_PASSWORD --env release
```

鍵を読めるのは署名するジョブだけで、そのジョブでは Gradle もエミュレータも動かさない。
ビルドは別のジョブで済ませ、未署名の APK を受け取って `apksigner` で署名する。ビルドの
プラグインや依存ライブラリが鍵に触れる機会を作らないため。署名した APK は、A と同じ点検を
通る。エミュレータに入れるのは、同じビルドを使い捨ての鍵で署名したもの。

GitHub に預けても、手元の鍵とパスワードのバックアップ（5 節）は要る。Secrets は
書き込めるが、読み出せない。

### 公開する前に

下書きのリリースに付いた APK を、いま入っているアプリの上から実機に入れる。上書きで
入れば、鍵は合っている。動きを見てから「Publish release」を押す。タグはその時に付く。
本物の鍵で署名した APK が端末に入るのは、ここが最初になる（予行演習は使い捨ての鍵）。
だめなら下書きを消す。下書きはリポジトリに書き込める人にしか見えず、誰にも配られていない。

リリースに置く APK は 1 つだけにする。Obtainium のような更新アプリは、APK が複数あると
どれを入れるかを利用者に聞く。

### 公開した後

リリースを公開すると、Actions の Published release が自動で動く。A や B で出した版でも、
手で出した版でも同じ。公開された APK そのものを取ってきて、次の 3 つを見る。

- 版、署名、証明書、ビルドしたコミットを読み戻す
- エミュレータ（Android 7.0 と 14）で、1 つ前のリリースの上から更新として入れ、起動する。
  どちらも本物の鍵で署名された APK なので、利用者の端末で起きることと同じになる
- 同じコミットを GitHub 上でビルドし直し、中のファイルを比べる。ビルドは、別のマシンで
  同じ結果になるとは限らない。違いは、ファイル名を挙げた警告になるだけで、失敗にはしない

ここが赤くなっても、公開した版は取り消せない。直した版を、次の版番号で出す。

過去の版も確かめられる。Actions → Published release → Run workflow で、タグ（`v0.22.1`
など）を入れる。空のままなら最新のリリースを見る。

以下の 1〜5 節は、鍵の作り方と、上の手順が中で行っていることの説明。

## 1. 鍵の生成（初回のみ）

```bash
keytool -genkeypair -v \
  -keystore ~/keys/anoterm-release-v2.jks \
  -alias anoterm \
  -keyalg RSA -keysize 4096 \
  -validity 10950 \
  -dname "CN=AnoTerm, OU=AnoTerm, O=AnoTerm, L=Unknown, ST=Unknown, C=JP"
chmod 600 ~/keys/anoterm-release-v2.jks
```

- `-dname` を明示してプロンプトを避ける。対話で入れると本名を打ちがち
- 有効期限は配布予定期間より長く取る（30 年）
- **キーストアを git にコミットしない**。`.gitignore` に `*.jks` がある

## 2. gradle.properties（git 管理外）

`~/.gradle/gradle.properties` に置く。リポジトリ内の `gradle.properties` ではない。

```
ANOTERM_STORE_FILE=/home/<user>/keys/anoterm-release-v2.jks
ANOTERM_STORE_PASSWORD=<keystore password>
ANOTERM_KEY_ALIAS=anoterm
ANOTERM_KEY_PASSWORD=<key password>
```

`~` は展開されないので絶対パスで書く。

`app/build.gradle.kts` はこれらを `project.findProperty` 経由で読む。旧名の `WANOTERM_*` も読むので、既存の設定はそのままでも動く。プロパティが
無い環境では `signingConfigs` が素通りし、署名なしでビルドされる。CI やクローン
直後でもビルドが通るのはそのため。

## 3. ビルド

普段は `tools/release/release.py` が行う。手で行うなら:

```bash
./gradlew clean assembleRelease --no-build-cache --no-configuration-cache --no-daemon
```

**コミットしていない変更がある状態でビルドしない。** APK には、ビルドしたときのコミットが
記録される（`META-INF/version-control-info.textproto`）。0.22.0 は、その版のコミットを
作る前の作業ツリーからビルドしたので、1 つ前の 0.21.0 のコミットが記録されている。
どのソースから出来た APK かを後から辿れなくなる。

`--offline` は使えない。R8 の Compose マッピング生成が追加の依存を取りに行く。

出力: `app/build/outputs/apk/release/app-release.apk`

## 4. 検証

```bash
apksigner verify --verbose --print-certs app/build/outputs/apk/release/app-release.apk
```

確認すること:

- `Verifies` が出ている
- v2 と v3 が `true`。v1 も付いているが、`apksigner` は Android 7.0 以上向けのアプリでは
  v1 を見ないので `false` と出る。`--min-sdk-version 21` を足すと v1 も検証して `true` になる
  （`build.gradle.kts` で v1・v2・v3 を明示している）
- **DN に本名が入っていない**
- 証明書 SHA-256 が `~/keys/anoterm-keystore-info-v2.txt` の記録と一致する

配布前に、実名やローカルパスが APK に混ざっていないことも見る:

```bash
strings app-release.apk | grep -iE "本名|/home/<user>|メールアドレス"
```

`tools/release/apkcheck.py` は、ここまでの確認をまとめて行う（`release.py` が呼ぶ）。
ダウンロードした APK がこのプロジェクトの物かを確かめるのにも使える:

```bash
python3 tools/release/apkcheck.py anoterm-X.Y.Z.apk --certificate project
```

## 5. バックアップ

鍵を失うと、そのアプリは二度と更新できない。

- キーストアファイルとパスワードを**別々の場所**に保管する
- パスワードをリポジトリ、共有ストレージ、チャットに置かない
- 退役した鍵は `~/keys/retired/` に隔離し、配布には使わない

## 3. Release AAB のビルド

```bash
./gradlew :app:bundleRelease
# 出力: app/build/outputs/bundle/release/app-release.aab
```

## 4. Play Console への upload（初回のみ）

1. Play Console → AnoTerm アプリを新規作成
2. **Setup → App integrity → App Signing** で「Play App Signing を使用」を有効化
3. Upload key（上記手順 1 で作成した key）の公開証明書を Play に登録
4. Play が App Signing key を生成して管理（AnoTerm はこの key を知らない）
5. 以後のリリースは Upload key で署名した AAB を Play にアップロード → Play が App Signing key で再署名 → ユーザに配信

## 5. 継続リリース

```bash
./gradlew :app:bundleRelease
# Play Console でアップロード
```

## セキュリティ注意

- **Upload keystore は絶対に git に入れない**（`.gitignore` で `*.jks` `*.keystore` 除外済み）
- Upload keystore / password を紛失した場合、Play Console で upload key のリセット申請が必要（審査に数日）
- CI で自動化する場合は GitHub Actions の encrypted secrets に入れる

## Debuggable

`app/build.gradle.kts` の buildTypes.release は `isMinifyEnabled=true` で debuggable は明示指定なし = default の `false`。
buildTypes.debug は `applicationIdSuffix=".debug"` で配布版と区別される。
