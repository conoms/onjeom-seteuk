# 온점 설치 안내

사용자가 이 주소로 설치를 부탁하면 아래 순서대로 한다. 설명은 짧고 쉽게 한국어로 한다. 사용자는 터미널이 익숙하지 않을 수 있는 교사다. 온점의 예전 이름은 세특 하네스이고, 플러그인과 명령어의 이름은 `onjeom`이다.

온점은 Claude, ChatGPT(Codex), Antigravity의 플러그인이다. **지금 대화하는 앱에만 설치한다.** 다른 앱에서도 쓰려면 그 앱에서 같은 문장을 다시 보내면 된다. 승인한 작성 규칙과 활동 기록은 세 앱이 함께 쓴다.

## 1. 설치할 수 있는 곳인지 확인

사용자의 컴퓨터에서 명령을 실행할 수 있어야 한다. 웹이나 휴대전화의 대화창, Claude 앱의 Chat·Cowork 탭에서는 설치할 수 없다. 이때는 컴퓨터에 설치한 앱에서 다음 중 하나를 열고 같은 문장을 다시 보내도록 안내하고 멈춘다.

- Claude 앱의 Code 탭
- ChatGPT 앱의 Codex
- Antigravity 앱

## 2. 플러그인 설치

지금 쓰는 앱의 항목만 따른다. 관리자 권한은 필요 없다. 작업 폴더 밖(사용자 폴더)에 저장하므로 권한이 제한된 환경이면 제한 없이 실행하도록 승인을 요청한다.

### Claude

`claude` 명령이 없으면 환경 변수 `CLAUDE_CODE_EXECPATH`에 적힌 실행 파일을 대신 쓴다.

```sh
claude plugin install onjeom --marketplace https://raw.githubusercontent.com/ghga20-ui/onjeom-seteuk/master/.claude-plugin/marketplace.json
```

설치된 자리는 `~/.claude/plugins/cache/onjeom/onjeom/<버전>`이다.

### ChatGPT(Codex)

`<자리>`를 `~/.seteuk-harness/plugin`으로 하여 [내려받기](#내려받기)를 실행한 뒤, 그 폴더의 절대 경로로 등록하고 설치한다.

```sh
codex plugin marketplace add "<자리>"
codex plugin add onjeom@onjeom
```

- `codex` 명령이 없으면 Windows는 `%LOCALAPPDATA%\OpenAI\Codex\bin` 아래에서 가장 최근의 `codex.exe`를, macOS는 앱 안의 `Contents/Resources/codex`를 쓴다.
- `plugin add`가 없는 버전이면 첫 명령만 실행한다. 사용자에게 앱을 다시 시작하고 플러그인 목록에서 `온점`을 골라 설치하도록 안내한다.

### Antigravity

`<자리>`를 `~/.gemini/config/plugins/onjeom`으로 하여 [내려받기](#내려받기)를 실행한다. 그 폴더에 두는 것으로 설치가 끝난다.

### 내려받기

`<자리>`에 있던 온점 파일은 새것으로 바뀐다. `<자리>`는 위에 적힌 폴더만 쓴다.

Windows PowerShell

```powershell
$to = "<자리>"
$tmp = Join-Path $env:TEMP "onjeom-plugin"
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
New-Item -ItemType Directory -Force $tmp, (Split-Path $to) | Out-Null
curl.exe -fsSL https://codeload.github.com/ghga20-ui/onjeom-seteuk/zip/refs/heads/plugin -o "$tmp\plugin.zip"
Expand-Archive -LiteralPath "$tmp\plugin.zip" -DestinationPath $tmp -ErrorAction Stop
if (Test-Path "$tmp\onjeom-seteuk-plugin\skills") {
  if (Test-Path $to) { Remove-Item $to -Recurse -Force }
  Move-Item "$tmp\onjeom-seteuk-plugin" $to
}
```

macOS, Linux

```sh
to="<자리>"
tmp=$(mktemp -d)
curl -fsSL https://codeload.github.com/ghga20-ui/onjeom-seteuk/tar.gz/refs/heads/plugin | tar -xz --strip-components 1 -C "$tmp"
[ -d "$tmp/skills" ] && mkdir -p "$(dirname "$to")" && rm -rf "$to" && mv "$tmp" "$to"
```

## 3. 준비 명령 실행

설치된 자리의 `skills/onjeom/scripts`에 있는 준비 명령을 한 번 실행한다. 온점이 쓸 전용 파이썬(약 15MB)을 사용자 폴더의 `.seteuk-harness`에 받는다. 컴퓨터에 있던 파이썬은 바꾸지 않는다. 1분쯤 걸리며, 느린 인터넷이면 더 걸리므로 제한 시간을 10분으로 둔다.

- Windows PowerShell: `& "<스킬 폴더>\scripts\setup.cmd"`
- Windows Git Bash: `"<스킬 폴더>/scripts/setup.cmd"`
- macOS, Linux: `sh "<스킬 폴더>/scripts/setup.sh"`

`준비 완료`가 나오면 성공이다. 예전 방식으로 설치한 온점이 남아 있다고 나오면 사용자에게 알린다. 그 폴더는 세 앱이 함께 쓰던 것일 수 있으므로, 쓰는 앱마다 플러그인을 설치한 뒤에 승인받아 준비 명령 뒤에 `remove`를 붙여 지운다.

## 4. 결과 안내

지금 쓰는 앱의 항목만 알려 준다.

| 앱 | 설치한 뒤 할 일 | 명령어 | 끌 AI 학습 설정 |
|---|---|---|---|
| Claude | 새 대화 시작 | `/onjeom` | `Settings > Privacy > Help Improve our AI models` |
| ChatGPT(Codex) | 앱을 다시 시작하고 `설정 > Hooks`나 입력창 위의 `Review hooks`에서 온점의 훅 승인. 터미널에서는 `/hooks` | `$onjeom` | `Settings > Data controls > Improve the model for everyone` |
| Antigravity | 새 대화 시작. 보이지 않으면 앱을 다시 시작 | `/onjeom` | `Settings > Account > Enable Telemetry` |

- 채점을 마친 활동 폴더를 열고 새 대화에 명령어를 입력하면 시작된다. 명령어 없이 세특을 써 달라고만 하면 온점이 실행되지 않는다. 처음에는 명령어 뒤에 `연습용 자료로 세특 작성`을 붙여 보기를 권한다.
- 학생 자료를 다루기 전에 앱의 AI 학습 설정을 끄도록 안내한다. 이름을 가명으로 바꾸어도 학생이 쓴 글의 내용은 전달된다. 설정은 사용자가 직접 바꾸도록 하며, 대신 바꾸지 않는다.
- ChatGPT(Codex)의 훅은 명단과 채점표 원본을 AI가 열지 못하게 막는 장치이고, 승인은 사용자가 직접 해야 한다. 대신 승인하거나 승인을 건너뛰는 설정을 쓰지 않는다.
- 실패하면 출력에 나온 까닭을 쉬운 말로 옮기고 멈춘다. 다른 방법으로 우회해 설치하지 않는다. 학교 통신망이 막은 경우 다른 인터넷(휴대전화 연결 등)에서 다시 설치하도록 안내한다.
- 설치한 대화에서 바로 세특 작업을 시작하지 않는다.

## 업데이트

승인한 작성 규칙과 활동 기록은 플러그인 폴더 밖의 `.seteuk-harness/wiki`에 있어 그대로 남는다.

- Claude: 아래 두 명령을 실행하고 앱을 다시 시작한다.
- ChatGPT(Codex): `codex plugin marketplace list`에 나온 `onjeom`의 위치가 `.seteuk-harness/plugin`이면 2번의 내려받기를, 아니면 `codex plugin marketplace upgrade onjeom`을 실행한다. 이어서 `codex plugin add onjeom@onjeom`을 실행하고 앱을 다시 시작한다. 훅 파일이 바뀌면 사용자가 다시 승인해야 한다.
- Antigravity: 2번의 내려받기를 다시 실행하고 새 대화를 시작한다.
- 플러그인이 예전 이름 `seteuk-harness`로 설치되어 있으면 업데이트되지 않는다. 아래 [삭제](#삭제)에서 `onjeom@onjeom`과 `plugins/onjeom`을 각각 `seteuk-harness@onjeom`과 `plugins/seteuk-harness`로 바꿔 지운 뒤 2번부터 새로 설치한다. Claude는 새로 설치하기 전에 `claude plugin marketplace update onjeom`을, ChatGPT(Codex)는 `codex plugin marketplace upgrade onjeom`을 실행한다.

```sh
claude plugin marketplace update onjeom
claude plugin update onjeom@onjeom
```

## 삭제

`.seteuk-harness/wiki`의 작성 규칙과 활동 기록은 지우지 않는다. 사용자가 이 기록까지 지워 달라고 분명히 말할 때만 폴더 이름을 알려 주고 승인받아 지운다.

- Claude: `claude plugin uninstall onjeom@onjeom`
- ChatGPT(Codex): `codex plugin remove onjeom@onjeom`
- Antigravity: `~/.gemini/config/plugins/onjeom` 폴더를 승인받아 지운다.
- 세 앱에서 모두 지웠으면 `.seteuk-harness`의 `python`과 `plugin` 폴더도 지워도 된다고 알린다.
