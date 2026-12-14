<div align="center">

![GrantFence 워드마크](docs/assets/grantfence-hero.png)

# GrantFence

**권한을 회수하고, 영향을 제한하고, 확인된 결과를 검증합니다.**

### AI Agent를 위한 런타임 권한 제어와 검증 가능한 효과 격리

[English](README.md) · [한국어](README.ko.md) · [문서 목차](docs/index.md) · [보안 정책](SECURITY.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![상태: 실험용 알파](https://img.shields.io/badge/status-experimental%20alpha-orange)

</div>

> **실험용 로컬 알파입니다. 외부 보안 감사를 받지 않았고, 운영 환경에 인증된 보안 제품이
> 아닙니다.** 검증 결과는 명시된 로컬 fixture 경로에 한정됩니다. 임의의 외부 작업이
> 중단됐다는 증거로 사용할 수 없습니다.

AI Agent는 권한을 위임하고 도구를 호출해 외부 작업을 시작할 수 있습니다. Agent 프로세스를
종료해도 이미 위임된 권한이나 외부로 전달된 작업이 자동으로 사라지지는 않습니다.
GrantFence는 선택한 도구 호출에 별도의 운영자 제어 경계를 둡니다. 독립 Broker가 범위가
정해진 Grant를 확인하고 신규 작업을 허용하거나 거부하며, 효과에 관한 증거를 기록합니다.
기존 Agent Framework를 대체하지 않으며 특정 LLM 제공자에 의존하지 않습니다.

**권한 회수는 회수된 계보에서 새로운 보호 작업의 예약을 차단합니다.** 이미 완료된 효과를
되돌리거나, 외부 시스템에 전달된 작업을 자동 취소하지는 않습니다. 과거 Receipt의 유효성과
현재 Enforcement도 서로 다른 관측입니다. 신뢰할 수 있는 종료 증거가 없으면 외부 결과는
`UNKNOWN`으로 남습니다.

## 먼저 실행하기

API 키, 모델 다운로드, Docker, 외부 서비스 없이 로컬 데모를 실행할 수 있습니다. Python
3.12와 `uv`가 필요합니다. GrantFence는 현재 PyPI에 공개되지 않았습니다. 검토된 소스 checkout에서:

```bash
uv python install 3.12.14
uv sync --locked --python 3.12.14 --managed-python --extra dev
uv run --locked grantfence demo --json
```

데모는 로컬 임시 상태에서 권한과 하위 Grant를 회수하고 차단되는지, 별도 Grant는 계속 동작하는지,
Broker 재시작 뒤에도 회수 상태가 유지되는지 확인합니다. 지연된 mock 외부 효과는 `UNKNOWN`으로
남습니다. 동기 SQLite Sink의 `CLOSED`는 해당 로컬 트랜잭션에만 적용됩니다. 실제 LLM이나 운영
도구를 호출하지 않습니다.

공식 MCP Python SDK Client에서 설치된 GrantFence stdio Proxy와 Broker를 거쳐 독립 fixture Sink까지
실행하려면:

```bash
DEMO_OUT="/tmp/grantfence-mcp-demo-$(date +%Y%m%d-%H%M%S)"
examples/installed-mcp-demo.sh "$DEMO_OUT"
# 먼저 결과 JSON과 independent-effect-sink.jsonl을 확인하세요.
rm -rf "$DEMO_OUT"
```

이 스크립트는 Wheel을 새로 빌드하고 MCP 추가 의존성을 설치하므로 `uv`와 패키지 저장소 접근이
필요합니다. 모델/API 키, 외부 MCP 서비스, 실제 Agent 설정은 사용하지 않습니다. 완료되면 별도
증거 디렉터리에 Transcript와 독립 JSONL Sink 기록을 남깁니다. 일반 MCP 외부 작업은 신뢰할 수
있는 종료 증거가 없으면 `UNKNOWN`입니다. 스크립트는 Broker 임시 상태와 토큰을 지우지만, 증거
디렉터리는 확인을 위해 남깁니다. 위의 마지막 명령은 직접 지정한 해당 증거 폴더만 삭제합니다.

## 실제 fixture 화면

다음 화면은 설치된 0.0.1a2 후보를 로컬 Broker 및 cooperative Sink에 연결해 캡처한 실제 화면입니다.
Agent A와 Agent B는 LLM이 아니라 결정론적 fixture 클라이언트입니다. 기록된 실행에서는 A의 회수 전
호출이 승인됐고, 회수 후 호출은 `403 / AUTHORITY_REVOKED`로 거절됐으며 예약 수는 `2 → 2`로
변하지 않았습니다. 독립 Grant를 가진 B는 이후에도 작업을 완료했습니다.

| 권한 계보 | 회수 영향 미리보기 |
|---|---|
| ![Authority Explorer의 독립 Grant와 위임 Grant 계보](docs/assets/alpha-demo-authority.png) | ![회수 대상 하위 Grant와 영향을 받지 않는 Grant, 불확실한 작업을 표시한 미리보기](docs/assets/alpha-demo-blast-radius.png) |

| 과거 Receipt와 현재 Enforcement | 등록 Sink 범위의 cooperative 종료 확인 |
|---|---|
| ![역사적 Receipt와 이후 현재 Sink 불일치](docs/assets/alpha-demo-history-current.png) | ![등록된 cooperative 계약 범위에서 CLOSED로 표시된 Receipt](docs/assets/alpha-demo-closed.png) |

`CLOSED` Receipt는 해당 Sink 계약에만 적용됩니다. 의도적으로 Sink를 되돌린 뒤 현재 상태는
`MISMATCH`가 되었지만 과거 Receipt 기록은 유지됐습니다. 일반 MCP 작업의 효과 종료를 증명한 것이
아닙니다. 상세 결과는 [로컬 검증 기록](docs/qualification.md)을 참고하세요.

## 주요 기능

- **범위가 정해진 위임:** 운영자가 등록된 도구 ID에 권한을 부여합니다. 하위 Grant는 부모의 범위나
  만료 시각을 넓힐 수 없습니다.
- **계보 단위 회수:** Grant를 회수하면 테스트된 범위에서 하위 Grant의 신규 예약도 거부됩니다.
  서로 독립적인 Grant는 계속 사용할 수 있습니다.
- **MCP stdio 중개:** 보호된 호출은 Proxy를 거쳐 Broker의 권한 확인과 예약 경로를 통과합니다.
  검증된 MCP fixture는 공식 SDK 2.2.0을 사용했습니다.
- **실험용 런타임 프로필:** Linux Bubblewrap과 macOS Seatbelt를 위한 제한된 실행 경로가 있습니다.
  macOS 프로필은 Apple의 deprecated `sandbox-exec`를 사용하며, 일반 OS Sandbox로 보장되지 않습니다.
- **협력 Sink 검증:** 효과를 직접 소유하고 fence를 원자적으로 적용하는 등록 Sink만 제한된 종료
  증거를 제공할 수 있습니다. 임의 MCP 서버를 자동으로 fence 처리하지 않습니다.
- **Receipt와 현재 상태의 분리:** Receipt는 기록 당시의 증거를 보존하고, 별도 challenge는 현재
  Enforcement를 확인합니다. 둘 중 하나가 다른 쪽을 대체하지 않습니다.
- **운영자 화면:** Control Center에서 권한 계보, 작업, Receipt, 미확인 항목과 읽기 전용 회수
  영향 미리보기를 볼 수 있습니다.

## 아키텍처

![GrantFence 로컬 아키텍처: Agent와 MCP 중개 경로가 Broker, Security Kernel, SQLite를 통과하고, cooperative Sink가 종료 증거를 제공하는 구조](docs/assets/architecture.svg)

Broker가 권한 판단, 예약, 회수 및 지원되는 로컬 효과 커밋을 담당합니다. Adapter와 Proxy는
호출을 전달하지만 권한을 발급하지 않습니다. 외부 작업은 Broker 트랜잭션 밖에서 계속될 수
있습니다. [아키텍처와 신뢰 경계](docs/architecture.md), [런타임 격리 범위](docs/runtime-isolation.md)를
읽어 보세요.

## 검증 현황

| 항목 | 결과 | 범위 |
|---|---|---|
| 전체 Python Regression | **158 통과, 8 건너뜀, 실패 0** | 기록된 macOS / Python 3.12.14 실행. 플랫폼 전용 및 선택 기능 테스트가 skip에 포함됩니다. |
| 독립 설치 | **8/8 프로필 통과** | Core, MCP, LangChain, LangChain+MCP, LangGraph, Agents SDK, Connect+MCP, 전체 선택 기능 |
| 독립 Closure Audit | **308 Receipt claim** | 304 `PROVEN`, 4 `UNKNOWN`, 이 표본에서 false `CLOSED` 0건. 이후 현재 불일치 9건, 미검증 관측 1건을 별도로 기록했습니다. |
| 실제 설치 후보 브라우저 시연 | **fixture 범위 통과** | 두 fixture Agent, 운영자 회수, 후속 호출 거부, 독립 Agent 지속 실행, cooperative Sink 및 상태 변화 확인 |

이 결과는 로컬 fixture에 대한 자동 검증이며 외부 보안 감사가 아닙니다. `UNKNOWN`은 성공으로
집계하지 않습니다.

### 통합 상태와 한계

- MCP: 공식 SDK 2.2.0 기반 Client → Proxy → Broker → local upstream → 독립 fixture Sink 경로를
  검증했습니다. 이미 전달된 외부 효과는 늦게 완료될 수 있습니다.
- LangChain, LangGraph, OpenAI Agents SDK: 일부 실제 framework 실행 경로를 offline/scripted model로
  검증했습니다. 임의 도구, Hosted Tool, 직접 Shell/Network 전체를 통제한다는 뜻은 아닙니다.
- Codex, Claude Code, Cursor: 설정 계획/fixture만 확인했습니다. a2에서 실제 Tool Call은 `NOT_RUN`입니다.
- 실제 격리 LLM 실행은 `BLOCKED`; 외부 모델 API를 호출하지 않았습니다.
- 정확한 0.0.1a2 Debian 검증, 실제 Codex Tool Call 및 외부 보안 검토는 각각 `NOT_RUN`입니다. GitHub Actions는 실행됐지만 취소됐고 통과하지 않았습니다: frontend job은 통과, Ubuntu test job은 실패, 설정된 macOS runner는 지원되지 않았습니다.
- 소스/IP 권리는 이 공개 후보에 대해 소유자가 확인했습니다. 외부 법률 검토를 의미하지 않으며, GitHub 저장소는 현재 비공개이며 공개 접근은 불가능합니다. 저장소 공개 준비 상태는 `PARTIAL`입니다.

일반 응답, Timeout, 취소 요청, 프로세스 종료, 제한된 시간 동안 효과를 관측하지 못한 사실,
Receipt 해시는 외부 작업이 끝났다는 증거가 아닙니다. 직접 Shell/Python/Network, Hosted Tool,
임의 Framework 경로, 같은 UID의 악성 코드와 자원 고갈 방어는 검증된 범위 밖입니다.
[호환성 표](docs/compatibility.md), [위협 모델](docs/threat-model.md), [보안 보장 범위](docs/security-guarantees.md)를
확인하세요.

## 연구 결과

회수 분석에서는 현재 단일 부모 계보와 하위 전파 모델에서 직접 subtree 회수가 이미 영향 집합의
단조 비용을 최소화한다는 결과를 얻었습니다. 별도 스케줄링 연구는 216개 시드 시나리오에서 정책별
1,512회 실행했습니다. Verification-aware 방식은 더 강한 고전 기준선보다 이점을 보이지 않았습니다.
새 스케줄러는 **NO-GO**이며 production FIFO는 유지합니다. 시뮬레이션은 합성·비보정 결과로 실제
운영 성능이나 알고리즘의 독창성을 주장하지 않습니다. [재현 가능한 연구 결과](docs/research/verified-containment-scheduling.md)
및 [ControlBench](docs/controlbench.md)를 보세요.

## 문서와 참여

- [문서 목차](docs/index.md) · [설치와 사용 안내](docs/install-quickstart.md) · [통합 호환성](docs/compatibility.md)
- [위협 모델](docs/threat-model.md) · [Cooperative Closure 계약](docs/contracts/remote-closure-v1.md)
- [기여 가이드](CONTRIBUTING.md) · [보안 정책](SECURITY.md) · [제3자 라이선스 고지](docs/third-party-notices.md)

저장소에는 MIT 라이선스와 제3자 고지가 있습니다. 소유자는 검토한 공개 후보의 소스/IP 권리를 확인했으며, 이는 독립적인 법률 검토가 아닙니다. 이 프로젝트는 PyPI에 공개되지 않았습니다.
