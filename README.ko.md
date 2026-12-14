<div align="center">

![GrantFence 워드마크](docs/assets/grantfence-hero.png)

# GrantFence

**권한을 회수하고, 영향을 제한하고, 확인된 결과를 검증합니다.**

### AI Agent를 위한 런타임 권한 제어와 검증 가능한 효과 격리

[English](README.md) · [한국어](README.ko.md) · [문서 목차](docs/index.md) · [보안 정책](SECURITY.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![상태: 실험용 알파](https://img.shields.io/badge/status-experimental%20alpha-orange)

</div>

> **실험용 로컬 알파입니다. 외부 보안 감사를 받지 않았고 운영 환경에 인증된 보안 제품이
> 아닙니다.** 아래 증거는 명시된 로컬 fixture 경로에 한정됩니다. 임의의 외부 작업이
> 중단됐다는 것을 증명하는 범용 Sandbox가 아닙니다.

AI Agent는 권한을 위임하고 도구를 호출해 외부 작업을 시작할 수 있습니다. Agent 프로세스를
종료해도 위임된 권한이 회수되지는 않을 수 있고, 이미 외부로 전달된 작업의 결과도 알 수 없습니다.
GrantFence는 선택한 도구 경로에 운영자가 관리하는 Broker를 둡니다. Broker가 범위가 정해진 권한을
확인하고 보호 작업을 허용하거나 거부하며 효과 관측 증거를 기록합니다. 기존 Agent Framework를
대체하지 않고 특정 LLM 제공자에도 의존하지 않습니다.

**권한 회수는 해당 Grant 계보에서 새로운 보호 작업의 예약을 차단합니다.** 이미 완료된 효과를
되돌리거나 외부 시스템에 전달된 작업을 자동 취소하지 않습니다. 과거 Receipt의 유효성과 현재
Enforcement는 서로 다른 관측입니다. 신뢰할 수 있는 종료 증거가 없으면 외부 결과는 `UNKNOWN`으로
남습니다.

## Before / After

아래 비교는 선택한 도구 경로가 GrantFence를 우회하는 경우와 Broker를 통과하는 경우를 설명합니다.
모든 Agent 환경이 똑같이 동작한다고 주장하는 것은 아닙니다.

| 선택한 경로에서 GrantFence를 사용하지 않을 때 | GrantFence를 통과할 때 |
|---|---|
| 등록된 Grant와 범위를 확인하는 GrantFence Broker가 해당 호출을 검사하지 않습니다. | Broker가 보호 작업을 허용하기 전에 등록된 권한을 확인합니다. |
| Agent 프로세스를 종료했다는 사실만으로 위임된 권한이 회수됐다고 할 수 없습니다. | 운영자가 Grant 계보를 회수하면 검증된 범위에서 이후 예약이 거부됩니다. |
| 외부로 이미 전달된 작업은 완료될 수 있고, GrantFence에는 결과 증거가 없을 수 있습니다. | 지원되는 증거를 별도로 기록합니다. 협력 Sink는 명시된 계약 범위에서만 종료를 증명하며, 그 외에는 `UNKNOWN`입니다. |
| 독립 Agent가 계속 동작하는지는 그 Agent의 권한과 실행 경로에 달려 있습니다. | 독립 Grant를 가진 fixture Agent B는 Agent A 회수 이후에도 실행을 계속했습니다. |

마지막 결과는 결정론적 fixture 클라이언트에서 나온 것으로 실제 LLM Agent 결과가 아닙니다. 범위와
증거는 [검증 기록](docs/qualification.md)을 참고하세요.

## 90초 fixture 데모

[90초 스크린샷 walkthrough 보기](docs/demo.md). 권한이 있는 두 fixture Agent의 호출부터 A 회수 및
차단, B의 계속된 실행, Sink 관측과 Receipt 상태까지 보여줍니다. **화면 녹화 GIF나 영상이 아니라
스크린샷 기반 walkthrough입니다.** Agent A와 B는 LLM 세션이 아닌 결정론적 fixture 클라이언트입니다.

| 권한 계보 | 읽기 전용 회수 영향 미리보기 |
|---|---|
| ![Authority Explorer의 독립 Root Grant와 위임 Grant](docs/assets/alpha-demo-authority.png) | ![회수 대상 하위 Grant와 독립 Grant, 불확실한 작업을 표시한 미리보기](docs/assets/alpha-demo-blast-radius.png) |

| 과거 Receipt와 현재 Enforcement | 등록된 협력 Sink 범위의 종료 확인 |
|---|---|
| ![역사적 Receipt와 이후 현재 Sink 불일치](docs/assets/alpha-demo-history-current.png) | ![등록 협력 계약 범위에서 CLOSED로 표시된 Receipt](docs/assets/alpha-demo-closed.png) |

기록된 브라우저 실행에서 A의 회수 전 호출은 승인됐고, 이후 호출은 `403 / AUTHORITY_REVOKED`로
거절됐습니다. A의 예약 수는 `2 → 2`로 유지됐고, 독립 Grant를 가진 B의 보호 효과는 성공했습니다.
두 협력 Sink는 각 fixture 계약 범위의 증거를 제공했습니다. 별도의 일반 MCP 작업 결과는 `UNKNOWN`으로
남았습니다. 이미지는 설치된 0.0.1a2 후보를 사용한 실제 Control Center 화면 캡처이며, UI 모형이
아닙니다.

## 아키텍처

```mermaid
flowchart LR
    Agent[Agent 또는 Framework] --> Adapter[MCP Proxy 또는 Framework Adapter]
    Adapter --> Broker[로컬 Broker 및 Security Kernel]
    Operator[운영자] --> Broker
    Broker <--> Store[(SQLite 권한 및 작업 상태)]
    Broker --> Tool[등록된 보호 도구]
    Tool --> Sink[Upstream 또는 Effect Sink]
    Sink -. 지원 계약 범위의 신뢰할 수 있는 종료 증거만 .-> Broker
```

권한 판단과 회수는 Broker가 담당합니다. Adapter는 호출을 전달하지만 권한을 발급하지 않습니다.
외부 네트워크 I/O 동안 데이터베이스 트랜잭션을 열어 두지 않습니다. 회수 전에 이미 전달된 작업은
외부에서 완료될 수 있습니다. [상세 아키텍처](docs/architecture.md)와
[아키텍처 다이어그램](docs/assets/architecture.svg)을 참고하세요.

## 빠른 실행

참조 데모에는 Python 3.12와 [`uv`](https://docs.astral.sh/uv/)가 필요합니다. API 키, 모델 다운로드,
Docker, 외부 서비스는 필요하지 않습니다. GrantFence는 PyPI에 공개되지 않았습니다. 소스 checkout에서:

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked grantfence demo --json
```

데모는 로컬 임시 상태에서 Root 및 위임 Grant의 회수, 독립 Grant의 계속된 실행, Broker 재시작 뒤
회수 상태 유지를 보여줍니다. 지연된 mock 원격 효과는 `UNKNOWN`으로 남습니다. 실제 LLM이나 운영 도구는
호출하지 않습니다. 동기 SQLite Sink의 `CLOSED`는 해당 로컬 트랜잭션에만 적용됩니다.

### 선택 사항: MCP fixture 실행

공식 MCP SDK Client에서 stdio Proxy와 Broker를 거쳐 로컬 upstream fixture 및 독립 JSONL Sink까지
실행하려면:

```bash
DEMO_OUT="/tmp/grantfence-mcp-demo-$(date +%Y%m%d-%H%M%S)"
examples/installed-mcp-demo.sh "$DEMO_OUT"
# 정리하기 전에 transcript와 독립 Sink 관측 파일을 확인하세요.
rm -rf "$DEMO_OUT"
```

MCP 추가 의존성을 설치하고 checkout에서 임시 Wheel을 빌드하므로 패키지 저장소 접근이 필요합니다.
API 키, 모델 API, 외부 MCP 서비스 또는 사용자 MCP 설정은 사용하지 않습니다. 실행 기록에는 회수 전
성공, 회수 후 거부, 예약 수, 독립 Grant 결과 및 Sink 관측이 들어갑니다. 신뢰할 수 있는 종료 fence
계약이 없는 일반 upstream 작업은 `UNKNOWN`으로 남습니다. Broker 임시 상태와 토큰은 정리되며 증거
폴더는 마지막 명령을 실행하기 전까지 보존됩니다.

## 설계 결정과 한계

- **권한은 Broker가 판단합니다.** Agent가 자기 ID, 등록 정보, 도구 경로 또는 운영자 권한을 입력할 수
  없습니다. 보호 경로는 정확히 등록된 도구 ID를 사용합니다.
- **회수는 선택적으로 적용됩니다.** Grant 계보에 따라 이후 어떤 예약이 거부되는지 결정합니다. 서로
  독립된 Grant는 다른 Grant 회수만으로 함께 회수되지 않습니다.
- **외부 취소를 가정하지 않습니다.** Timeout, 취소 승인 메시지, 프로세스 종료, 일반 MCP 응답 또는
  유한한 시간 동안 효과를 보지 못한 사실은 외부 작업 중단 증거가 아닙니다. 증거가 부족하면 `UNKNOWN`을
  유지합니다.
- **종료 확인은 계약 범위에 한정됩니다.** 효과를 직접 소유하고 문서화된 fence를 강제하는 등록 Sink만
  제한된 `CLOSED` 증거를 제공할 수 있습니다. 임의 원격 작업 취소나 과거 효과의 롤백을 뜻하지 않습니다.
- **범용 Sandbox가 아닙니다.** 직접 Shell/Python/Network, Hosted Tool, 미등록 경로, 임의 Framework
  실행, 같은 UID 악성 코드 및 자원 고갈 방어는 검증 범위 밖입니다.
- **운영 스케줄러는 FIFO를 유지합니다.** Verification-aware 스케줄링 연구는 합성·비보정 실험에서
  **NO-GO**였습니다. 새로운 최적화 알고리즘이나 성능 우위를 주장하지 않습니다.

평가 전에 [위협 모델](docs/threat-model.md), [보안 보장 범위](docs/security-guarantees.md),
[협력 종료 계약](docs/contracts/remote-closure-v1.md)을 확인하세요.

## 기술 스택과 제가 구현한 것

**기술 스택:** Python 3.12+, 표준 라이브러리 SQLite, 검증된 MCP 경로용 공식 MCP Python SDK 2.2.0,
React/TypeScript Control Center. Framework 패키지는 선택 설치 항목입니다. offline/scripted model 검증은
실제 LLM 실행이 아닙니다. 정확한 버전은 [`pyproject.toml`](pyproject.toml)과
[`frontend/package.json`](frontend/package.json)에 있습니다.

**이 저장소에서 구현한 내용:** 권한 커널과 Broker 기반 Grant 수명주기, 영속 SQLite 상태와 Receipt 경로,
범용 MCP stdio Proxy, Framework Adapter, 로컬 참조 Sink, Control Center, 결정론적 Regression 및
ControlBench fixture를 만들고 통합했습니다. 이는 저장소의 구현 범위를 설명하며, 독립 보안 감사나
인증을 뜻하지 않습니다.

## 검증 현황

보존된 0.0.1a2 후보 검증 기록은 **Python 테스트 158 통과, 8 건너뜀**, **독립 Wheel 설치 프로필 8/8**,
**308개 Receipt claim의 독립 Closure Audit에서 false `CLOSED` 0건**입니다. 모두 특정 로컬 범위의
결과이지 외부 인증이 아닙니다. 상세 내용은 [검증 기록](docs/qualification.md)을 참고하세요.
현재 GitHub 소스 문서 revision은 동결된 Wheel 및 sdist와 별개의 revision입니다.

| 영역 | 상태 |
|---|---|
| MCP stdio fixture | 공식 SDK 2.2.0으로 검증. 일반 외부 in-flight 효과는 `UNKNOWN`일 수 있음 |
| LangChain / LangGraph / OpenAI Agents SDK | 선택한 offline runtime 경로 검증. Hosted 및 미검증 경로는 제외 |
| Codex / Claude Code / Cursor | Fixture 설정 계획만 확인. a2 실제 Client 호출은 `NOT_RUN` |
| 정확한 a2 Debian 검증 | `NOT_RUN` |
| 실제 격리 LLM 검증 | `BLOCKED` |
| GitHub Actions | 취소됐고 통과하지 않음: frontend 통과, Ubuntu 테스트 실패, 설정된 macOS runner 미지원 |
| 외부 보안 검토 | `NOT_RUN` |
| 저장소 접근 | GitHub 저장소는 비공개이며 이 소스 업로드는 공개 접근이 불가능함 |

소유자는 검토된 공개 후보의 소스/IP 권리를 확인했습니다. 이는 독립적인 법률 검토가 아닙니다.
공개 준비 상태는 `PARTIAL`이며 PyPI 배포는 하지 않았습니다. Framework 범위와 버전은
[호환성 표](docs/compatibility.md)를 참고하세요.

## 문서

- [설치 및 MCP 빠른 시작](docs/install-quickstart.md) · [데모 walkthrough](docs/demo.md)
- [아키텍처](docs/architecture.md) · [호환성](docs/compatibility.md)
- [검증 세부 정보](docs/qualification.md) · [ControlBench](docs/controlbench.md)
- [기여 가이드](CONTRIBUTING.md) · [보안 정책](SECURITY.md) · [MIT 라이선스](LICENSE)

[English README](README.md) · [전체 문서 목차](docs/index.md) · [제3자 고지](THIRD-PARTY-NOTICES.md)
