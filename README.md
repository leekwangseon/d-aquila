<img src="assets/d-aquila.svg" width="72" alt="" />

# D-aquila

D-aquila는 어느 클러스터에나 설치해 쓰는 통합 관제 도구입니다. 서버 한 대부터 수백 대까지, 서버 상태, CPU와 GPU, 저장소와 디스크, 전력과 온도, 로그, 장애 알림과 리포트를 한 화면에서 봅니다.

Slurm, GPU, 병렬 저장소, 서버의 관리 보드(BMC)는 있으면 스스로 찾아 함께 보여 주고, 없으면 그 부분만 나오지 않습니다. 서버와 저장 장비를 만든 회사도 가리지 않습니다.

처음 설치하면 보기만 하는 [관제 전용](#관제-전용과-전체-설치)이 기본입니다. 작업 제출은 Open OnDemand 같은 전용 도구에 맡기고, 원하면 작업 제출, 파일, Jupyter까지 D-aquila에서 하는 전체 설치를 고를 수 있습니다.

`D`는 DASAN DATA를 뜻하고, `aquila`는 독수리를 뜻합니다. 그래서 로고도 독수리의 머리입니다. 클러스터와 서버 전체 상황을 하늘에서 내려다보듯 조망한다는 의미를 담고 있습니다.

- Slurm 클러스터와 Linux 서버: [설치](#설치)
- Windows 서버 한 대: [Windows 설치 파일](#windows-설치-파일)

## Windows 설치 파일

> **GitHub Releases에 있는 설치 파일은 2026년 7월의 오래된 버전입니다. 새로 설치할 때 쓰지 마세요.** 그 뒤에 더한 기능과 고친 보안 문제가 들어 있지 않고, 로그인이 없으며, 프로그램을 끄면 저장한 설정이 사라집니다. 이미 설치했다면 `127.0.0.1`(그 PC 안)에서만 여세요.

지금은 다음 둘 중 하나로 설치하세요. 둘 다 이 저장소의 코드를 씁니다.

- Python으로 바로 실행: [Windows 설치](#windows-설치)
- 설치 파일을 직접 만들어서 쓰기: [Windows 단일 설치 파일 배포](#windows-단일-설치-파일-배포)

## Windows 단일 설치 파일 배포

아래 명령으로 만든 `D-aquila-Windows-Setup.exe` 파일 하나를 최종 사용자에게 주면 됩니다.

1. `D-aquila-Windows-Setup.exe` 더블클릭
2. 설치 위치 확인
3. 바탕화면/시작 메뉴 아이콘 선택
4. 설치
5. 설치 완료 후 D-aquila Windows Edition 자동 실행

이 단일 EXE 안에 설치 마법사와 D-aquila 실행 런처가 함께 들어 있습니다. 사용자는 Python, PowerShell 스크립트, Inno Setup 같은 별도 도구를 설치할 필요가 없습니다.

배포자는 Windows 빌드 PC에서 다음 명령으로 GitHub Release용 단일 설치 파일을 만듭니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package-windows-setup.ps1
```

완료 후 생성되는 파일:

```text
dist\release\D-aquila-Windows-Setup.exe
```

## D-aquila Windows Edition

Windows 서버 단독 관제를 위한 Windows Edition을 제공합니다. 이 모드는 Slurm 클러스터 관리가 아니라, Windows 서버에 직접 설치해서 해당 서버의 자원을 확인하는 용도입니다.

### Windows Edition에서 수집하는 항목

- CPU 사용률, 코어 수, 부팅 시간, 업타임
- 메모리 사용률, 사용량, 가용량
- 디스크 사용률, 파일시스템/드라이브별 용량
- 디스크 I/O, 네트워크 송수신량
- NVIDIA GPU가 있으면 `nvidia-smi`로 읽은 GPU 사용률, 온도, 전력, GPU 메모리
- Windows 이벤트 로그(System, Security, Application)에 있었던 일
- Windows 서버 한 대를 노드 하나로 보여 주는 화면

`관리/설정`에는 점검 결과, 장비 보증, 장애 알림(GPU 고장과 과열, 저장 공간 부족, 장비 보증 등), 이름과 위치, 여러 클러스터, 백업이 있습니다.

### Windows 설치

관리자 PowerShell에서 실행합니다.

```powershell
cd C:\path\to\d-aquila
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -CreateDesktopShortcut
```

설치 후 실행:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-windows.ps1 -Port 8000
```

브라우저에서 접속:

```text
http://localhost:8000
```

Windows Edition에는 로그인이 없습니다. 그래서 그 PC 안에서만 열립니다(`127.0.0.1`). 다른 PC에서도 열려면 `start-windows.ps1 -HostAddress 0.0.0.0`으로 실행하고 `install-windows.ps1 -OpenFirewall`로 포트를 엽니다. 그러면 그 PC에 접속할 수 있는 사람은 누구나 상태와 이벤트 로그를 볼 수 있으므로, 방화벽에서 필요한 PC만 허용하세요. 로그인이 없는 동안에는 `localhost`, 서버의 IP, 서버의 이름으로만 열립니다. 다른 이름으로 열려면 `D_AQUILA_ALLOWED_HOSTS`에 그 이름을 적으세요.

실행 파일(EXE)로 만든 것은 설정과 기록을 `C:\ProgramData\D-aquila`에 저장합니다. 여기에 쓸 수 없으면 실행 파일 옆의 `D-aquila-data` 폴더에 저장합니다. 스크립트로 실행한 것은 설치 폴더의 `generated`에 저장합니다.

### Windows 실행 파일 패키징

납품용 Windows 서버에서 Python 실행 명령 대신 실행 파일 형태가 필요하면 PyInstaller 패키징 스크립트를 사용할 수 있습니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package-windows.ps1
```

완료 후 다음 실행 파일이 생성됩니다.

```text
dist\D-aquila-Windows\D-aquila-Windows.exe
```

### Windows 설치 마법사 만들기

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package-windows-setup.ps1
```

완료 후 다음 설치 파일이 생성됩니다.

```text
dist\release\D-aquila-Windows-Setup.exe
```

사용자는 이 파일 하나만 더블클릭해서 설치 마법사를 진행하면 됩니다. 설치 후 시작 메뉴와 선택한 경우 바탕화면 아이콘에서 D-aquila Windows Edition을 실행할 수 있습니다. Inno Setup은 다른 방식의 설치 파일을 만들 때만 쓰고, 보통은 필요 없습니다.

## 주요 기능

- OS 계정 기반 로그인
- 단독 서버와 Slurm 클러스터 모두 지원
- CPU, 메모리, 디스크, 디스크 I/O, 네트워크, 업타임 모니터링
- 노드와 작업이 실시간으로 움직이는 입체 클러스터 화면. [벽에 거는 TV](#벽에-거는-화면)에 가득 채워 볼 수 있음
- 1초, 5초, 10초마다 새 값이 들어오는 실시간 그래프, 게이지, 노드 지도, 노드별 추이. 지난 1시간부터 석 달까지 돌아볼 수 있음
- Slurm 노드 상태, 작업 큐, CPU/GPU 할당률, GPU 풀 요약
- 함께 쓰는 Lustre 저장소의 사용량과 그 뒤에 있는 서버(MDS, OSS)의 상태
- Open OnDemand로 가는 작업 제출 버튼
- 코드 없이 누르고 고르기만 하는 [관리/설정](#관리설정) 화면
- 사람과 그룹마다 다르게 주는 권한
- 새로 더한 Slurm 노드와 저장소 서버를 스스로 찾아 값을 모음. 다른 서버는 웹에서 더하고 뺌
- node_exporter와 [GPU 측정 프로그램](#gpu-측정-프로그램)(NVIDIA, AMD, Intel) 기반 관제와 수집 상태 확인
- 서버 전체의 전력(관리 보드 BMC), GPU 온도와 전력, 센서 온도
- iDRAC처럼 팬, 전원 장치, 메모리까지 모든 서버의 [부품 상태와 하드웨어 기록](#서버-부품과-하드웨어-기록)을 한 화면에
- 웹 화면과 로그인 서버가 답하는지, 백업 같은 작업이 제때 끝났는지 [지켜보기](#서비스-감시). 인증서가 끝나기 전에도 알림
- 스위치, UPS, 랙 전원 장치의 [고장과 정전](#스위치와-전원-장치). 남은 배터리 시간과 포트마다 연결 상태까지
- 지금 있는 장애와 지난 장애를 한곳에서 찾고 보고서로 쓰는 [장애](#지금-문제가-있는지-보기) 화면. 어느 화면을 보고 있어도 브라우저 탭에 장애 수가 나옴
- 언제 어느 서버에서 무슨 일이 있었고 무엇을 하면 되는지 쉬운 말로 알려 주는 [로그](#로그와-변경-기록) 화면
- 누가 언제 로그인하고 무엇을 바꿨는지 적는 [변경 기록](#변경-기록)
- 서버를 자동으로 찾아 그리는 3D 랙. 관리자는 끌어서 배치를 바꿈
- 화면에 보이는 서버 이름을 관리자가 바꿈. 서버의 실제 이름은 그대로
- 서버 한 대의 상태, 그래프, 메모, 지금까지 [있었던 일](#서버-한-대의-모든-것)과 교체한 부품을 한 화면에서 보고 `서버 이력서`로 인쇄
- 버전이 다르거나 같은 모델보다 메모리, GPU가 모자란 서버와 보증이 끝나 가는 장비 찾기
- 메모리 오류, SSD 수명, 케이블의 전송 오류처럼 [고장 나기 전의 조짐](#메모리-오류와-전송-오류)을 알림
- 한 달이나 한 해 동안의 가동률, 장애, 작업, 전력, 할 일을 정리한 [리포트](#리포트). GPU나 저장 공간을 [늘릴 때가 되었는지](#긴-기간과-늘릴-때)도 나옴. 서명할 [점검 보고서](#다른-리포트와-메일)와 [인수인계서](#인수인계서), 장비 현황, 사용량. Excel 파일과 정한 때에 보내는 메일
- [여러 클러스터](#여러-클러스터)를 한 화면에서 보고, 소식이 끊긴 클러스터를 알림
- 장애 시작과 해결을 [메일, Teams, 텔레그램, Slack으로 알림](#장애-알림). 급한 장애만 받을 수도 있고, 아무도 맡지 않으면 [한 번 더 알림](#아무도-맡지-않을-때). D-aquila 서버가 꺼졌다 켜진 것도 알림
- 저장소 장애는 저장소 담당자에게만 보내는 것처럼 [받는 곳](#받는-곳-더하기)을 나눔. 알림이 정말 나가는지 [하루에 한 번 확인](#알림이-가는-길)하고, 훈련으로 시험해 볼 수도 있음
- [점검 일정](#점검-일정)을 적어 두면 서버를 끄고 점검하는 동안에는 알리지 않고, 가동률에서도 뺌
- Prometheus, Grafana, Zabbix 같은 [다른 프로그램에서도](#다른-프로그램에서-읽기) 장애와 상태를 읽을 수 있음
- 설정과 기록을 매일 밤 [백업](#백업)하고, 다른 서버의 폴더에도 사본을 둘 수 있음
- 버튼 하나로 바꾸는 한국어와 영어 화면
- Docker Compose 기반 원클릭 설치

전체 설치에는 다음도 있습니다.

- 터미널 없이 쓰는 Slurm 작업 화면: 제출, 상태, 실시간 출력, 취소·보류·재실행, 지난 작업
- 로그인한 Linux 계정으로 작업 제출과 제어, 작업 하나가 쓸 수 있는 자원 제한
- 웹에서 파일 올리기, 받기, 고치기
- 계산 노드에서 JupyterLab을 실행해 브라우저로 열기 (노트북, 터미널)
- 작업 템플릿과 승인 워크플로우
- 작업이 실패하면 제출한 사람에게 메일로 알림

## 소프트웨어 스택

- Frontend: HTML, CSS, Vanilla JavaScript (그래프도 외부 라이브러리 없이 그립니다)
- 3D View: Three.js
- Backend: Python, FastAPI, Uvicorn
- Auth: Linux PAM 기반 OS 계정 로그인
- Monitoring: Prometheus API, node_exporter, GPU 측정 프로그램(NVIDIA, AMD, Intel), IPMI exporter. 서버에 있으면 `lctl`(Lustre)과 `ipmitool`(BMC)도 씁니다.
- Scheduler: Slurm CLI 연동 (`sinfo`, `squeue`, `scontrol`, `sacct`. 전체 설치에서는 `sbatch`, `scancel`, `sacctmgr`도)
- Deployment: Docker, Docker Compose, Bash installer

## 기본 구조

D-aquila는 로그인 노드 또는 마스터 노드에 설치하는 것을 기본으로 합니다.

- 로그인/마스터 노드: D-aquila 웹 UI와 API, Prometheus, Slurm 명령
- CPU 계산 노드: node_exporter
- GPU 계산 노드: node_exporter + [GPU 측정 프로그램](#gpu-측정-프로그램)
- Lustre 저장소 서버(MDS, OSS): node_exporter. 없어도 상태와 디스크 사용량은 나옵니다. ([Lustre 저장소](#lustre-저장소))
- 서버의 관리 보드(BMC, iDRAC, iLO): 설치할 것이 없습니다. D-aquila가 전력을 직접 묻습니다. ([전력과 온도](#전력과-온도))

노드에는 Prometheus가 필요하지 않습니다. Prometheus는 마스터 노드에서 각 노드의 exporter가 재는 값을 읽어 옵니다. 노드에서는 exporter만 실행하면 됩니다.

## 설치

로그인 노드 또는 관리 노드에서 root 권한으로 실행합니다. Ubuntu와 Rocky Linux에서 같은 명령을 씁니다. 다음 환경에서 관제 전용과 전체 설치를 모두 확인했습니다.

| 운영체제 | Slurm |
| --- | --- |
| Ubuntu 24.04 | 23.11 |
| Rocky Linux 10 (SELinux 켜짐) | 26.05 |
| Rocky Linux 9 (SELinux 켜짐) | 22.05 |
| Rocky Linux 8 | 20.11 |

어느 Slurm 버전이든 서버에 설치된 Slurm 명령을 그대로 쓰므로, 컨테이너의 버전을 맞출 필요가 없습니다. ([Slurm 연동](#slurm-연동))

Docker가 없으면 `install.sh`가 설치하고, 설치만 되고 꺼져 있으면 켭니다. Podman은 지원하지 않습니다. `podman-docker` 패키지가 있으면 `docker` 명령이 Podman을 실행하므로, 지운 뒤 설치하세요.

```bash
git clone https://github.com/leekwangseon/d-aquila.git
cd d-aquila
sudo bash scripts/install.sh
```

설치하는 동안 서버가 다음 주소에 연결할 수 있어야 합니다. 인터넷에 연결되지 않은 서버라면 [인터넷 없이 설치](#인터넷-없이-설치)를 보세요.

| 주소 (모두 443 포트, HTTPS) | 언제 |
| --- | --- |
| `github.com` | 코드를 내려받을 때 |
| `get.docker.com`, `download.docker.com`, 운영체제의 패키지 저장소 | Docker가 없을 때 |
| `registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com` | D-aquila의 바탕 이미지와 Prometheus를 받을 때 |
| `deb.debian.org`(80 포트), `pypi.org`, `files.pythonhosted.org` | D-aquila 이미지를 만들 때 |
| `github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com` | [노드에 exporter를 설치](#노드에-exporter-설치)할 때 |

설치 프로그램은 서버를 바꾸기 전에 모두 묻습니다. `Enter`만 누르면 관제 전용으로, 이 서버의 모든 IP에서 열리고 관리자만 로그인하는 설정이 됩니다. 서버에 Prometheus가 없으면 하나 켤지도 묻습니다.

```text
What is D-aquila for here? / D-aquila를 어떻게 쓰나요?
  1) monitor  Only watch. Slurm and the jobs of the users are left alone. / 관제만 합니다. Slurm과 사용자의 작업에는 손대지 않습니다.
  2) full     Submit jobs, open files and start Jupyter as well. / 작업 제출, 파일, Jupyter까지 웹에서 합니다.

Select / 선택 [1]:

With which address shall people open D-aquila? / 어느 IP로 D-aquila를 여나요?
  1) all              Every address of this server, also after it changes. / 이 서버의 모든 IP. 나중에 IP가 바뀌어도 열립니다.
  2) 10.0.0.5         Only this one (eno1). / 이 IP로만 엽니다 (eno1).
  3) 192.168.7.9      Only this one (eno2). / 이 IP로만 엽니다 (eno2).
  4) tunnel           None, only through an SSH tunnel to this server. / IP로는 열지 않고, SSH 터널로만 엽니다.

Select / 선택 [1]:

Who may sign in? / 누가 로그인할 수 있나요?
  1) admins    Administrators of this server. / 이 서버의 관리자만 로그인합니다.
  2) everyone  Everybody with an account on this server. / 이 서버에 계정이 있는 모두가 로그인합니다.

Select / 선택 [1]:
```

설치가 끝나면 열 주소를 알려 줍니다. 브라우저에서 `https://<서버 IP>:8443`을 엽니다.

이때 브라우저가 경고합니다. 이 서버가 스스로 만든 인증서라서 그렇고, 비밀번호는 암호화됩니다. `고급`을 누르면 그 아래에 계속하는 링크가 나옵니다. (아이폰과 맥의 Safari는 `세부사항 보기`) 경고를 없애는 방법은 [접속 암호화](#접속-암호화)에 있습니다.

`tunnel`을 골랐다면 내 PC에서 다음을 실행해 둔 채 `http://localhost:8000`을 엽니다.

```bash
ssh -L 8000:127.0.0.1:8000 <계정>@<서버>
```

묻지 않고 정하려면 `D_AQUILA_BIND`에 `all`, `tunnel`, 또는 IP를 적습니다.

```bash
sudo D_AQUILA_BIND=10.0.0.5 bash scripts/install.sh
```

처음 화면은 영어입니다. 위쪽 막대나 로그인 화면의 `한국어` 버튼을 누르면 한국어로 바뀌고, 이 문서의 메뉴 이름은 한국어 화면을 기준으로 적었습니다. ([화면 언어](#화면-언어))

### 인터넷 없이 설치

인터넷이 되는 다른 Linux 서버에서 필요한 것을 파일 하나로 만듭니다. 그 서버에는 Docker가 있어야 하고, CPU의 종류(x86_64, aarch64)가 설치할 서버와 같아야 합니다.

```bash
git clone https://github.com/leekwangseon/d-aquila.git
cd d-aquila
sudo bash scripts/install.sh --pack /tmp/d-aquila-offline.tar
```

이 파일을 설치할 서버로 옮긴 뒤 실행합니다. Docker와 Docker Compose는 운영체제의 패키지로 먼저 설치해 두세요. (Ubuntu는 `docker.io`와 `docker-compose-v2`) 업데이트할 때도 같습니다.

```bash
tar -xf d-aquila-offline.tar
cd d-aquila
sudo bash scripts/install.sh --offline
```

노드에 설치하는 측정 프로그램(node_exporter)도 두 종류의 CPU에 맞게 들어 있습니다. 설치한 뒤 [이름을 적어 배포](#이름을-적은-서버에만-설치)하면 이 파일에서 나눠 주므로 노드에도 인터넷이 필요 없습니다. GPU 노드의 DCGM exporter는 들어 있지 않으니, 그 이미지를 GPU 노드의 Docker에 따로 넣어 두세요.

### 접속 암호화

로그인 비밀번호는 서버의 비밀번호입니다. 그래서 새로 설치하면 처음부터 HTTPS로 암호화되어 중간에서 엿볼 수 없습니다. 주소는 `https://<서버 IP>:8443`입니다. `http://<서버 IP>:8000`을 열어도 그리로 넘어가고, 8000 포트에서는 비밀번호를 받지 않습니다. 인증서는 D-aquila가 만들고, 서버의 주소가 바뀌거나 끝나는 날이 가까워지면 스스로 새로 만듭니다.

전에 암호화 없이 설치한 서버는 업데이트해도 그대로입니다. 다음을 한 번 실행하면 켜지고, 그 뒤로는 업데이트해도 유지됩니다.

```bash
sudo D_AQUILA_TLS=self bash scripts/install.sh
```

브라우저는 이 서버가 스스로 만든 인증서를 모르므로 경고합니다. `고급`(Safari는 `세부사항 보기`)을 누르고 그 아래 링크로 계속 들어가도 암호화는 됩니다. 크롬과 엣지는 일주일이 지나거나 인증서가 바뀌면 다시 묻습니다. 경고를 없애려면 `관리/설정`의 `접속 암호화`에서 파일을 내려받아 PC나 휴대전화에 등록합니다. 이 메뉴가 보이지 않는 사용자에게는 관리자가 파일을 나눠 주세요. 누구에게나 같은 파일입니다. 등록한 PC는 이 서버가 만드는 다른 인증서도 믿게 되므로, 이 서버의 관리자를 믿을 수 있을 때만 등록하세요.

이 서버의 인증서를 이미 받아 두었다면 두 파일의 전체 경로를 적습니다. 경고가 나오지 않습니다. 인증서 파일에는 이 서버의 인증서가 맨 앞에, 중간 인증서가 그 뒤에 있어야 합니다. (`fullchain.pem`)

```bash
sudo D_AQUILA_TLS_CERT=/etc/pki/tls/certs/hpc.crt D_AQUILA_TLS_KEY=/etc/pki/tls/private/hpc.key bash scripts/install.sh
```

- 새로 받은 파일을 같은 곳에 두면 10분 안에 바꿔 씁니다. 다시 켜지 않아도 됩니다.
- 키와 맞지 않거나 끝난 인증서면 D-aquila는 암호화 없이 켜지고, 이유를 `접속 암호화` 화면과 로그에 적고 알림으로도 보냅니다. 전에 쓰던 인증서가 아직 유효하면 그것을 계속 씁니다.
- 처음 켤 때 다른 프로그램이 8443 포트를 쓰고 있으면 8444부터 8449 가운데 빈 포트를 쓰고, 어느 포트인지 알려 줍니다. 직접 정하려면 `D_AQUILA_TLS_PORT=9443`처럼 적습니다.
- 암호화하지 않으려면 `D_AQUILA_TLS=off`를 붙여 설치합니다. 이것도 업데이트할 때 유지됩니다.
- SSH 터널로만 열 때는 터널이 이미 암호화하므로 켜지 않습니다. 나중에 다른 PC에서도 열리게 바꾸면 그때 켜집니다.
- 켜져 있어도 이 서버로 만든 SSH 터널은 전과 같이 `http://localhost:8000`으로 열립니다. 다른 서버를 거쳐 오는 터널은 마지막 구간이 암호화되지 않으므로 8443 포트로 만들고 `https://localhost:8443`을 여세요.
- HTTPS 프록시를 앞에 두었다고 알려 주면(`D_AQUILA_COOKIE_SECURE=true`) 켜지 않고, 켜져 있었다면 끕니다. ([켜는 방법](#켜는-방법))
- D-aquila가 만든 인증서와 키는 `generated/tls`에 있고 root만 읽을 수 있습니다. 이 폴더를 지우면 PC에 다시 등록해야 합니다. [백업 사본](#백업)에는 넣지 않으므로, 새 서버로 옮긴 뒤에도 다시 등록합니다.

### 방화벽

이 서버의 방화벽이 켜져 있으면 설치 프로그램이 찾아서 D-aquila가 쓰는 포트를 엽니다. 무엇을 열었고 어떻게 다시 닫는지는 마지막에 알려 줍니다.

| 포트 | 쓰는 곳 |
| --- | --- |
| 8443 | 사람들이 여는 [암호화된 주소](#접속-암호화) |
| 8000 | `http://`로 연 사람을 8443으로 보내고, 연결된 [클러스터](#여러-클러스터)의 소식을 받습니다. 암호화하지 않으면 사람들도 이 포트로 엽니다. |

| 방화벽 | 하는 일 |
| --- | --- |
| firewalld (Rocky Linux) | D-aquila를 여는 네트워크 카드의 영역(zone)에서 엽니다. `trusted`처럼 모두 받는 영역은 그대로 둡니다. |
| ufw (Ubuntu) | 엽니다. |
| 직접 만든 nftables, iptables 규칙 | 바꾸지 않고, 포트를 열어야 한다고 알려 줍니다. |

- 처음 설치할 때, 여는 IP를 바꿀 때, 접속 암호화를 켤 때만 엽니다. 업데이트할 때 닫혀 있으면 여는 명령만 알려 줍니다. 그사이 일부러 닫았을 수 있기 때문입니다.
- 8000 포트를 닫아 두었거나 일부 컴퓨터에만 열어 두었다면 8443 포트도 모두에게 열지는 않고, 모두에게 여는 명령만 알려 줍니다. 전처럼 일부에만 열려면 8000 포트와 같은 규칙을 8443 포트에도 만드세요.
- SSH 터널로만 열 때, HTTPS 프록시 뒤에 둘 때(`D_AQUILA_COOKIE_SECURE=true`), 로그인을 껐을 때는 열지 않습니다.
- 방화벽을 직접 관리한다면 `D_AQUILA_OPEN_FIREWALL=false`를 붙여 설치하세요. 여는 명령만 알려 줍니다. 반대로 `true`를 붙이면 업데이트할 때도 엽니다.
- 회사나 학교에 따로 있는 방화벽 장비는 서버에서 알 수 없습니다. 같은 네트워크에서는 열리는데 밖에서 안 열리면 네트워크 담당자에게 D-aquila를 여는 주소의 TCP 포트(보통 8443)를 열어 달라고 하세요.

### 서버의 IP가 바뀔 때

설치한 뒤 다른 곳으로 옮기는 서버라면 `all`(기본값)로 설치하세요. IP가 바뀌면 새 IP로 열기만 하면 되고, 다시 설치하지 않습니다.

한 IP로만 열게 설치했다면 그 IP가 없어진 뒤에는 D-aquila가 켜지지 않습니다. 설치 프로그램을 다시 실행하면 어느 IP로 열지 다시 묻습니다.

`/etc/hosts`나 DNS 서버도 함께 바꿨다면 서버를 다시 켜거나 다음을 실행하세요. 컨테이너는 켜질 때 읽은 내용을 계속 씁니다.

```bash
sudo docker restart d-aquila d-aquila-prometheus
```

노드와 이어지는 내부 IP까지 바뀌었다면, 노드의 방화벽은 아직 예전 IP에만 열려 있습니다. [exporter를 설치하는 명령](#이름을-적은-서버에만-설치)을 그 노드들에 한 번 더 실행하면 새 IP에 엽니다.

옮겨 갈 곳에서 `172.17.0.0/16` 대역을 쓴다면 Docker와 겹칩니다. Docker를 설치하기 전에 `/etc/docker/daemon.json`에 다른 대역을 적어 두세요.

```json
{"default-address-pools": [{"base": "10.213.0.0/16", "size": 24}]}
```

### 운영 중인 서버에 처음 설치할 때

D-aquila는 컨테이너 안에서 돌지만, Docker 자체는 서버의 네트워크와 방화벽을 건드립니다. `install.sh`는 Docker를 켜기 전에 다음을 확인합니다. 통신이 끊길 수 있으면 아무것도 바꾸지 않고 멈춘 뒤, 먼저 실행할 명령을 알려 줍니다.

| 확인하는 것 | 이유 |
| --- | --- |
| 네트워크 대역 | Docker는 `172.17.0.0/16`을 자기 것으로 씁니다. 라우터 너머에 같은 대역이 있으면 그쪽과 통신이 끊깁니다. |
| 저장하지 않은 방화벽 설정 | Docker가 처음 켜질 때 firewalld가 설정 파일을 다시 읽습니다. `--permanent` 없이 열어 둔 포트가 닫힙니다. |
| 패킷 전달 (`net.ipv4.ip_forward`) | 계산 노드가 이 서버를 거쳐 밖으로 나가는데 이 설정이 파일에 없으면, 서버를 다시 켠 뒤 Docker가 전달을 막을 수 있습니다. 설치는 계속하고 마지막에 알려 줍니다. |
| 커널 모듈 | Rocky Linux 10은 Docker에 필요한 모듈을 `kernel-modules-extra`에 따로 둡니다. 실행 중인 커널에 맞는 것을 설치합니다. |

이미 Docker를 쓰고 있는 서버에서는 Docker를 바꾸지 않습니다.

## 관제 전용과 전체 설치

| | 관제 전용 (`monitor`) | 전체 (`full`) |
| --- | --- | --- |
| 하는 일 | 노드, 작업 큐, 그래프, 전력, 온도, 로그, 3D 랙, 장애 알림 | 여기에 작업 제출과 취소, 파일, Jupyter, 승인 워크플로우 |
| 로그인할 수 있는 사람 | 관리자 | 서버 계정이 있는 모두 |
| 서버에 쓰는 곳 | 설치 폴더 | 설치 폴더, 홈 폴더, `/run/faillock` |
| Slurm 명령 | `sinfo`, `squeue`, `sacct`, `scontrol show`, `sacctmgr show event`, `sreport cluster utilization` | 제출과 제어 명령도 |
| Prometheus | 있는 것을 읽기만 함 | 없으면 함께 켜고, 노드 목록을 관리 |

로그인할 수 있는 사람과 Prometheus는 기본값이며 아래 설정으로 바꿉니다.

처음 설치할 때 묻습니다. 묻지 않고 설치하려면 앞에 적습니다.

```bash
sudo D_AQUILA_MODE=monitor bash scripts/install.sh
```

나중에 바꿀 때도 같습니다. 작업 기록, 설정, 랙 배치는 그대로 남고, 실행 중인 작업에는 영향이 없습니다.

```bash
sudo D_AQUILA_MODE=full bash scripts/install.sh
```

**이 선택이 생기기 전에 설치한 서버는 업데이트해도 전체 설치 그대로입니다.**

### 관제 전용의 설정

모두 `sudo 이름=값 bash scripts/install.sh`처럼 앞에 붙이고, 업데이트할 때는 다시 적지 않아도 유지됩니다.

| 이름 | 기본값 | 뜻 |
| --- | --- | --- |
| `D_AQUILA_BIND` | `all` | 접속을 받을 이 서버의 IP. `all`이면 모든 IP에서, `tunnel`이면 SSH 터널로만 받습니다. |
| `D_AQUILA_LOGIN` | `admins` | `everyone`이면 서버 계정이 있는 사람은 누구나 로그인할 수 있습니다. 로그와 관리/설정 화면은 여전히 역할을 받은 사람에게만 보입니다. |
| `D_AQUILA_ADMIN_USERS` | | 관리자로 볼 계정. 쉼표로 구분합니다. |
| `D_AQUILA_ADMIN_GROUPS` | `sudo` | 관리자로 볼 그룹. `root`와 `wheel`은 적지 않아도 관리자입니다. |
| `D_AQUILA_TLS` | `self` | 새로 설치하면 HTTPS로 엽니다. `off`면 암호화하지 않습니다. ([접속 암호화](#접속-암호화)) |
| `D_AQUILA_AUTH_MODE` | `pam` | `disabled`면 로그인하지 않습니다. SSH 터널로만 받을 때 쓸 수 있고, 이 서버에 접속할 수 있는 사람은 누구나 로그까지 봅니다. |
| `D_AQUILA_PROMETHEUS_URL` | `http://localhost:9090` | 읽을 Prometheus |
| `D_AQUILA_COLLECT` | `false` | `true`면 D-aquila가 Prometheus를 직접 켜고 노드 목록을 관리합니다. 켠 Prometheus에는 이 서버에서만 접속할 수 있습니다. |
| `D_AQUILA_ONDEMAND_URL` | | Open OnDemand 주소 |

로그인할 수 있는 사람은 관리자와, 관리자가 [사람과 권한](#사람과-권한) 화면에서 역할을 준 사람입니다. `sudo`로 설치한 사람이 관리자 그룹에 없으면 `D_AQUILA_ADMIN_USERS`에 넣고 알려 줍니다.

### 작업 제출은 Open OnDemand에서

Open OnDemand 주소를 정하면 위쪽에 `작업 제출` 버튼이 나오고, 누르면 새 탭에서 그 주소가 열립니다. 설치할 때 정하거나 `관리/설정`의 `연결`에서 바꿉니다.

```bash
sudo D_AQUILA_ONDEMAND_URL=https://ondemand.example.com bash scripts/install.sh
```

Open OnDemand는 D-aquila에 들어 있지 않으므로 [공식 문서](https://osc.github.io/ood-documentation/latest/)를 보고 따로 설치하세요. 지원하는 운영체제가 정해져 있습니다. 로그인도 따로 합니다.

### 서버를 바꾸지 않습니다

- 설치할 때 바꾸는 것은 세 가지입니다. Docker가 없으면 설치하고, 방화벽이 켜져 있으면 D-aquila가 쓰는 포트(8000, 8443)를 열고([방화벽](#방화벽)), 1분마다 디스크 상태를 읽는 타이머를 하나 더합니다([디스크와 저장소 장비](#디스크와-저장소-장비)). 백업을 다른 곳에도 두기로 하면 그 일을 하는 타이머가 하나 더 생깁니다([백업](#백업)). 커널, Slurm, 네트워크 설정은 바꾸지 않습니다.
- 제출, 취소, 파일, Jupyter 기능은 화면에서만 숨기는 것이 아니라 서버 프로그램에서 빠집니다. 관리자도 쓸 수 없습니다.
- 저장소 서버와 관리 보드(BMC)에서는 값을 읽기만 합니다. 설정을 바꾸거나 전원을 끄고 켜는 기능은 없습니다.
- 서버의 파일 시스템은 읽기 전용으로 연결하고, 설치 폴더의 `generated`에만 씁니다. 로그인해도 홈 폴더를 만들지 않습니다.
- `/run`, `/proc`, `/sys`, `/dev`에서는 D-aquila가 읽는 것만 하나씩 연결합니다. 서버의 다른 프로그램들이 서로 주고받는 통로는 컨테이너에 보이지 않습니다. 전체 설치도 같습니다.
- 설치 폴더 옆에 `/opt/d-aquila-root`가 생깁니다. 업데이트하기 전의 버전과 노드에 설치할 프로그램처럼 root가 쓰는 것을 여기에 두며, D-aquila는 이 폴더를 바꿀 수 없습니다. D-aquila를 지울 때는 이 폴더도 함께 지우세요.
- 비밀번호를 틀린 횟수를 세는 서버(`pam_faillock`)에서는 횟수를 적는 `/run/faillock`도 연결합니다. 여기에 쓸 수 없으면 서버가 로그인을 거부하기 때문입니다. 설치 프로그램이 알아서 정합니다.
- 컨테이너가 뜬 뒤에 서버에 새로 마운트한 폴더는 컨테이너 안에서 읽기 전용이 되지 않습니다. `docker restart d-aquila`를 실행하면 읽기 전용이 됩니다. Docker가 25보다 오래됐거나 커널이 5.12보다 오래된 서버(Rocky Linux 8)에서는 따로 마운트된 폴더가 모두 그렇습니다. 어느 경우든 D-aquila에는 그곳에 쓰는 기능이 없습니다.
- 설치가 끝난 뒤에는 인터넷에 연결하지 않습니다. 장애 알림이나 리포트를 받을 곳을 적기 전에는 아무것도 보내지 않습니다. [다른 D-aquila에 소식을 보내는 일](#여러-클러스터)도 관리자가 연결 코드를 넣어야 시작합니다.
- 설치 폴더의 `docker-compose.override.yml`은 전체 설치에서만 읽습니다.

## 노드에 exporter 설치

D-aquila가 직접 수집할 때(전체 설치, 또는 `D_AQUILA_COLLECT=true`), `install.sh`는 노드에 exporter를 어떻게 설치할지도 묻습니다.

```text
How shall the exporters get onto the nodes? / 노드에 exporter를 어떻게 설치하나요?
  1) plan              Only list the nodes. Nothing is changed on them. / 노드 목록만 만듭니다. 노드는 바꾸지 않습니다.
  2) generate-scripts  Also write scripts to run on the nodes. / 노드에서 실행할 스크립트도 만듭니다.
  3) deploy            Install them on every node over SSH. / SSH로 모든 노드에 설치합니다.

Select / 선택 [1]:
```

### 1. plan

가장 안전한 기본 모드입니다. 노드는 바꾸지 않고, Slurm 설정에서 노드 목록을 읽어 Prometheus용 목록 파일과 리포트만 만듭니다.

생성 예:

```text
/opt/d-aquila/generated/exporters/install-report.txt
/opt/d-aquila/generated/prometheus/file_sd/node-exporter.json
/opt/d-aquila/generated/prometheus/file_sd/dcgm-exporter.json
```

### 2. generate-scripts

각 노드에서 실행할 수 있는 exporter 설치 스크립트를 만듭니다. 내용을 살펴본 뒤 직접 실행하고 싶을 때 씁니다.

생성 예:

```text
/opt/d-aquila-root/exporters/scripts/install-node-exporter-remote.sh
/opt/d-aquila-root/exporters/scripts/install-dcgm-exporter-remote.sh
```

### 3. deploy

마스터 노드에서 SSH로 각 계산 노드에 접속해 exporter를 자동 배포합니다.

- 모든 노드에 node_exporter 설치
- GPU 노드에 DCGM exporter 구성
- Prometheus file_sd target 자동 생성
- 배포 결과 리포트 생성

직접 모드를 지정할 수도 있습니다.

```bash
sudo bash scripts/install.sh deploy
```

### 이름을 적은 서버에만 설치

저장소 서버처럼 Slurm에 없는 서버나 나중에 더한 노드에는 이름을 적어 설치합니다. 적은 서버에만 설치하고, 다른 서버는 건드리지 않습니다.

```bash
cd /opt/d-aquila
sudo bash scripts/setup-exporters.sh deploy mds01 oss01 oss02
```

서버가 많으면 번호를 묶어 적습니다. 셸이 대괄호를 바꾸지 않게 작은따옴표로 감싸세요. 한 번에 2,000대까지 됩니다.

```bash
sudo bash scripts/setup-exporters.sh deploy 'gpu[01-20]' 'cpu[001-120,125]' nas1
```

### 한꺼번에 설치하고, 안 된 서버만 다시

`deploy`는 20대씩 나란히 설치합니다. 답하지 않거나 로그인이 멈춘 서버는 정한 시간이 지나면 건너뛰므로 다른 서버가 기다리지 않습니다. 끝나면 잘된 서버와 안 된 서버의 이름을 이유별로 모아 보여 줍니다. 이유를 고친 뒤 안 된 서버에만 다시 설치하세요.

```bash
sudo bash scripts/setup-exporters.sh deploy --again
```

- 서버마다 나온 내용은 `/opt/d-aquila/generated/exporters/deploy-logs`에 서버 이름으로 있습니다.
- 나란히 설치할 서버의 수는 `D_AQUILA_EXPORTER_AT_ONCE=5`처럼, 서버 하나를 기다리는 시간(초)은 `D_AQUILA_EXPORTER_SECONDS=600`처럼 명령 앞에 붙여 바꿉니다.
- 도중에 `Ctrl+C`로 멈추면 남은 서버도 `--again`으로 이어서 설치할 수 있습니다.
- 한 대만 이름을 적어 다시 설치해도 아직 안 된 다른 서버는 `--again`이 계속 기억합니다. 이름을 적지 않고 모든 노드에 설치하면 목록을 새로 만듭니다.

### 예전 프로그램이 남은 서버

D-aquila를 업데이트해도 다른 서버에 설치한 디스크와 서비스를 읽는 프로그램은 그대로입니다. 전처럼 지켜보지만, 새로 알아보게 된 고장과 이상 징후는 그 서버에서 알려 드리지 못합니다. 그런 서버가 있으면 `관리/설정`의 `연결`에 이름과 실행할 명령이 나옵니다. 지금 답하는 서버만 나오고, 새것으로 바꾸면 몇 분 안에 사라집니다. 이미지로 부팅하는 노드는 이미지에도 새것을 넣어야 다시 켠 뒤에도 그대로입니다.

### 노드에서 하는 일

- 이 서버의 `root`가 비밀번호 없이 노드에 SSH로 접속할 수 있어야 합니다. 안 되는 노드는 건너뛰고, 키를 등록하는 명령을 알려 줍니다. 비밀번호를 물어보는 일은 없습니다.
- node_exporter는 이 서버가 한 번 내려받아 나눠 주므로 노드에는 인터넷이 없어도 됩니다. DCGM exporter는 GPU 노드의 Docker나 Podman이 직접 내려받습니다.
- 이미 node_exporter가 실행 중인 노드는 그대로 두고 그것을 씁니다.
- 디스크 상태와, 멈춘 서비스나 빠진 폴더를 1분마다 읽는 작은 프로그램 두 개도 함께 들어갑니다. ([디스크와 저장소 장비](#디스크와-저장소-장비), [서버의 서비스와 폴더](#서버의-서비스와-폴더))
- 노드의 방화벽(firewalld, ufw)이 켜져 있으면 9100 포트를 이 서버에만 엽니다. GPU 노드는 9400 포트도 같습니다. `D_AQUILA_OPEN_FIREWALL=false`를 붙이면 열지 않습니다.
- 끝나면 이 서버에서 값이 오는지 확인합니다. `UNREACHABLE`은 설치했지만 연결되지 않는다는 뜻입니다. 중간의 방화벽을 확인하세요.

Slurm이 없는 클러스터에서는 위처럼 [서버의 이름을 적어](#이름을-적은-서버에만-설치) 설치합니다.

노드에서 node_exporter를 지우려면 그 노드에서 다음을 실행합니다.

```bash
sudo systemctl disable --now node-exporter d-aquila-disks.timer
sudo rm -rf /etc/systemd/system/node-exporter.service /etc/systemd/system/d-aquila-disks.* /etc/systemd/system/d-aquila-states.service /etc/systemd/system/d-aquila-look.service /opt/d-aquila-exporters /var/lib/d-aquila
```

방화벽에 더한 규칙은 `sudo firewall-cmd --list-rich-rules`나 `sudo ufw status`에 9100 포트로 나옵니다. 함께 지우면 됩니다.

### GPU 측정 프로그램

`deploy`는 NVIDIA GPU가 있는 서버에 dcgm-exporter를 설치합니다. 다른 GPU는 그 회사의 프로그램을 서버에 켜 두고, `관리/설정`의 `연결`에 `gpu01:5000`처럼 서버와 포트를 적으면 됩니다. 여러 회사의 GPU가 섞여 있어도 함께 나옵니다.

| GPU | 프로그램 | 보통의 포트 |
| --- | --- | --- |
| NVIDIA | dcgm-exporter | 9400 |
| NVIDIA | nvidia_gpu_exporter | 9835 |
| AMD | device-metrics-exporter | 5000 |
| AMD | node_exporter의 `drm` 수집기. 사용률과 메모리만 나옵니다 | 9100 |
| Intel | XPU Manager | 프로그램의 설명서 |

AMD와 Intel의 값은 만든 회사의 문서에 나온 이름으로 읽으며, 실제 장비에서는 아직 확인하지 못했습니다. D-aquila가 설치된 서버의 GPU(NVIDIA, AMD)는 이런 프로그램이 없어도 나옵니다.

## 디스크리스 클러스터

디스크 없이 이미지로 부팅하는 노드는 다시 켜면 `deploy`로 설치한 exporter가 사라집니다. `deploy`는 그런 노드를 찾아 이름을 알려 줍니다. node_exporter는 노드 이미지에 넣어 두세요. Warewulf에서는 다음과 같이 합니다. 4.6보다 오래된 버전에서는 `image` 대신 `container`를 씁니다.

```bash
cd /opt/d-aquila
sudo bash scripts/setup-exporters.sh generate-scripts
sudo wwctl image list
sudo wwctl image exec --bind /opt/d-aquila-root/exporters/scripts:/mnt <이미지> /bin/bash /mnt/install-node-exporter-remote.sh
```

노드를 다시 켜면 새 이미지가 적용됩니다. 지금 켜져 있는 노드에는 `deploy`로 바로 설치할 수 있습니다.

DCGM exporter는 설치할 때 GPU가 있어야 해서 이미지에 넣는 스크립트가 없습니다. GPU 노드를 다시 켠 뒤 마스터 노드에서 다시 배포하세요.

```bash
cd /opt/d-aquila
sudo bash scripts/setup-exporters.sh deploy
```

## 업데이트

GitHub의 최신 코드를 서버에 반영합니다.

```bash
cd ~/d-aquila
git pull
sudo bash scripts/install.sh
```

업데이트하면 D-aquila가 다시 시작되어 다시 로그인해야 합니다. 열어 둔 화면은 1분 안에 스스로 새 화면으로 바뀝니다. 저장하지 않은 내용이 있으면 기다렸다가 화면 아래에 알려 줍니다. 2026년 12월 24일 이전 버전의 화면은 스스로 바뀌지 않으니 한 번만 `F5`로 새로고침하세요.

관제 전용인지 전체인지, 처음 설치할 때 지정한 값, 설치 폴더의 `.env`에 직접 추가한 값은 그대로 유지됩니다. 바꾸려면 새 값을 앞에 붙여 다시 실행하세요.

```bash
sudo D_AQUILA_HOME_DIR=/data/home bash scripts/install.sh
```

2026년 12월 24일 버전에서 로그인에 관한 보안 문제를 고쳤습니다. 그 전 버전을 쓰고 있다면 꼭 업데이트하세요. 업데이트한 뒤에는 다음을 확인하세요.

- **디스크 상태**: 전에 설치한 측정 프로그램은 디스크를 읽지 않습니다. 한 번 더 배포하면 고장 난 디스크가 랙 그림과 점검 결과에 나옵니다. Slurm에 없는 서버(Lustre 저장소 서버 등)는 이름을 적어야 합니다. `관리/설정`의 `연결`에 그 서버들의 이름이 들어간 명령이 나옵니다.

  ```bash
  cd /opt/d-aquila && sudo bash scripts/setup-exporters.sh deploy
  cd /opt/d-aquila && sudo bash scripts/setup-exporters.sh deploy mds01 oss01 oss02
  ```

- **바뀐 점**: 관리자가 처음 로그인하면 개요에 `이번 업데이트로 바뀐 점`이 할 일과 함께 나옵니다. `확인했습니다`를 누르면 다른 관리자에게도 다시 나오지 않습니다. 나중에는 `관리/설정`의 메뉴 아래 `바뀐 점 보기`에서 볼 수 있습니다. 새로 설치한 서버에는 나오지 않습니다.
- **장애 알림**: 새로 생긴 알림(디스크 고장, 서버 부품 고장, 장비 보증, D-aquila 서버가 꺼졌다 켜짐)은 전에 알림을 하나라도 켜 두었다면 저절로 켜집니다. 원하지 않는 것은 `관리/설정`의 `장애 알림`에서 끄세요.
- **맡은 사람이 없을 때**: 급한 장애를 한 번 더 알리는 일은 저절로 켜지지 않습니다. 쓰려면 `관리/설정`의 `장애 알림`에서 켜세요. ([아무도 맡지 않을 때](#아무도-맡지-않을-때))

전에 설치한 서버의 주소는 업데이트해도 바뀌지 않습니다. 새로 설치하는 서버만 처음부터 HTTPS로 열립니다. `http://<서버 IP>:8000`으로 열고 있다면 한 번만 이렇게 업데이트해 비밀번호를 암호화하세요. 쓰던 주소로 열어도 새 주소로 넘어갑니다. ([접속 암호화](#접속-암호화))

```bash
sudo D_AQUILA_TLS=self bash scripts/install.sh
```

예전 버전은 따로 정하지 않으면 SSH 터널로만 열렸고, 그렇게 설치한 서버는 업데이트해도 그대로입니다. 다른 PC에서 바로 열려면 한 번만 이렇게 업데이트하세요. 접속 암호화를 켜고 [방화벽](#방화벽)도 함께 엽니다.

```bash
sudo D_AQUILA_BIND=all bash scripts/install.sh
```

### 업데이트가 잘못되면

업데이트하기 전에 지금 쓰는 버전을 보관해 둡니다. 새 버전을 만들지 못하거나, 켰는데 2분 안에 응답하지 않거나, 도중에 `Ctrl+C`로 멈추면 설치 프로그램이 전에 쓰던 버전을 스스로 다시 켭니다. 무슨 일이 있었는지 말해 주고, 새 버전이 남긴 기록은 `/opt/d-aquila/generated/update-failed.log`에 둡니다.

새 버전이 켜지기는 했지만 마음에 들지 않으면 직접 돌아갑니다. 화면에서 고친 설정과 기록은 그대로 남습니다.

```bash
sudo bash scripts/install.sh --back
```

- 설치 프로그램을 마지막으로 실행하기 전의 버전 하나만 보관합니다.
- 업데이트하는 동안 서버가 꺼졌다면 켠 뒤에 설치 프로그램을 다시 실행하세요.

### 버전

`관리/설정`의 왼쪽 메뉴 아래와 리포트의 끝에 `2026-12-25 · a304ab30`처럼 날짜와 번호로 나옵니다. 문의할 때 알려 주세요. 뒤에 `+`가 있으면 내려받은 뒤에 파일을 고친 것입니다. 알 수 없으면 알 수 없다고 나옵니다. 나온 지 180일이 지난 버전이면 그 아래에 회색으로 적어 둡니다. D-aquila가 스스로 인터넷에서 새 버전을 찾지는 않습니다.

### 문의용 파일

도움을 청할 때는 `관리/설정`의 왼쪽 메뉴 아래에 있는 `문의용 파일 만들기`를 누르세요. 버전, 점검 결과, 연결 상태, 켜진 뒤의 오류가 한 파일에 모입니다. 저장하기 전에 화면에서 내용을 모두 읽을 수 있습니다. 화면이 열리지 않으면 설치할 때 받은 `d-aquila` 폴더에서 다음을 실행합니다. D-aquila나 Docker가 꺼져 있어도 됩니다.

```bash
sudo bash scripts/install.sh --support
```

- **서버의 이름과 주소가 들어 있습니다.** 비밀번호, 계정 이름, 메일 주소, 서버의 로그는 넣지 않습니다. 설정은 정해 둔 것만 값까지 적고, 나머지는 개수나 이름만 적습니다.
- 명령으로 만든 파일에는 D-aquila 자신의 로그 마지막 부분도 들어갑니다. 아는 계정 이름과 메일 주소는 지우지만, 넘기기 전에 한 번 읽어 보세요.
- D-aquila는 이 파일을 아무 데도 보내지 않습니다.

### 노드에 다시 배포

노드 exporter까지 다시 배포해야 하면:

```bash
sudo bash scripts/install.sh deploy
```

## 로그인 방식

기본 인증 방식은 PAM 기반 OS 계정 로그인입니다.

```text
D_AQUILA_AUTH_MODE=pam
```

사용자는 서버의 Linux 계정과 비밀번호로 로그인합니다. LDAP, Active Directory, FreeIPA 계정도 됩니다. D-aquila에 LDAP 주소를 따로 넣지 않습니다. 서버가 SSSD, nslcd, winbind 같은 방법으로 이미 연결돼 있으면 그대로 쓰입니다. 서버에서 다음 명령에 계정이 나오고 그 계정으로 `ssh` 로그인이 되면 D-aquila에서도 됩니다.

```bash
getent passwd <계정>
```

비밀번호는 컨테이너가 아니라 서버의 PAM이 확인합니다. 그래서 `ssh`와 같은 규칙이 적용됩니다.

- 비밀번호를 바꾸거나 계정을 잠그면 다음 로그인부터 바로 반영됩니다. 이미 로그인한 사람은 `D_AQUILA_AUTH_SESSION_SECONDS`가 지날 때까지 유지됩니다.
- 계정을 지우면 1분 안에 로그인이 풀립니다. LDAP 계정은 서버가 그 계정을 잊은 때부터 1분입니다. (SSSD는 보통 90분까지 기억합니다.) 다만 LDAP에 속한 그룹이 없던 계정은 지워진 것인지 LDAP이 응답하지 않는 것인지 구별할 수 없어, 위의 시간이 지나야 풀립니다. 바로 막으려면 `사람과 권한`에서 그 이름을 빼거나 D-aquila를 다시 시작하세요.
- 만료된 계정, 접근이 허용되지 않은 계정, 로그인 셸이 `nologin`이나 `false`인 계정은 비밀번호가 맞아도 거부합니다.
- `pam_faillock`을 쓰는 서버에서는 D-aquila에서 틀린 횟수도 함께 셉니다.
- `pam_mkhomedir`나 `pam_oddjob_mkhomedir`를 쓰는 서버에서는 첫 로그인 때 홈 폴더를 만듭니다. 관제 전용에서는 만들지 않습니다.
- LDAP 그룹에도 [역할](#사람과-권한)을 줄 수 있습니다. 그룹이 바뀌면 1분 안에 반영됩니다.
- LDAP 서버가 잠시 응답하지 않아도 로그인한 사람은 쓰던 권한 그대로 계속 씁니다. 8시간이 지나거나 D-aquila를 다시 시작하면 LDAP이 돌아올 때까지 기다려야 합니다. LDAP에 속한 그룹이 없는 사람은 서버의 그룹으로 받은 권한만 15분 뒤에 멈추고, LDAP이 돌아오면 다시 로그인하지 않아도 이어집니다.

비밀번호를 여러 번 틀리면 잠시 막습니다.

- 한 주소에서 같은 계정으로 10분 안에 5번 틀리면 막힙니다. 다른 PC에서는 그 계정으로 로그인할 수 있습니다. 주소를 바꿔 가며 틀리면 계정마다 20번, 계정을 바꿔 가며 틀리면 주소마다 50번에서 막힙니다.
- 횟수와 시간은 `D_AQUILA_LOGIN_MAX_FAILURES`(기본 5)와 `D_AQUILA_LOGIN_BLOCK_MINUTES`(기본 10)로 바꿉니다. 계정별, 주소별 한도도 같은 비율로 바뀝니다.
- 바로 풀려면 `docker restart d-aquila`를 실행합니다. 이때 모든 사용자의 로그인이 풀립니다.
- 실패한 로그인은 계정, 접속 주소와 함께 [변경 기록](#변경-기록)에 남습니다. 서버에 없는 계정 이름은 비밀번호를 잘못 적은 것일 수 있어 적지 않습니다.

PAM 서비스는 `/etc/pam.d/d-aquila`, `sshd`, `login` 가운데 먼저 있는 것을 씁니다. `ssh` 로그인에 OTP 같은 추가 인증을 쓰는 서버에서는 비밀번호만으로 로그인할 수 없으므로, D-aquila용 규칙을 따로 만들어야 합니다. `sshd` 규칙에 로그인할 때마다 실행되는 프로그램(`pam_exec`)이 있으면 D-aquila에 로그인할 때도 실행되며, 원하지 않으면 역시 규칙을 따로 만드세요. 다음은 추가 인증 없이 비밀번호만 확인하는 예입니다. 보안 정책에 맞는지 먼저 확인하세요.

```text
# /etc/pam.d/d-aquila (Rocky, RHEL)
auth     include  password-auth
account  required pam_nologin.so
account  include  password-auth
session  include  password-auth
```

```text
# /etc/pam.d/d-aquila (Ubuntu, Debian)
@include common-auth
account  required pam_nologin.so
@include common-account
@include common-session
```

확인에는 서버에 있는 Python(`python3`, `platform-python`, `python2`)을 사용합니다. 서버에 Python이 없으면 로컬 계정만 `/etc/shadow`로 확인합니다. 이 방식을 끄려면 설치 폴더의 `.env`에 다음 줄을 넣고 `install.sh`를 다시 실행하세요.

```text
D_AQUILA_AUTH_SHADOW_FALLBACK=false
```

아직 안 되는 것도 있습니다.

- 홈 폴더가 Kerberos 인증을 쓰는 NFS(`sec=krb5`)에 있으면 파일을 열 수 없습니다.

### autofs로 연결되는 홈 폴더

전체 설치에서 파일과 작업 출력을 볼 때 해당합니다. 접속할 때 연결되는 홈 폴더(`autofs`, systemd automount)도 됩니다. 연결은 서버가 하고 컨테이너는 그 결과를 전달받습니다. 홈 폴더가 `/home`이 아니면 autofs가 관리하는 폴더를 `D_AQUILA_HOME_DIR`로 지정하세요.

- 서버에서 autofs를 다시 시작하면 D-aquila도 몇 초 안에 스스로 다시 시작해 새로 연결합니다. 이때 로그인이 풀리므로 다시 로그인해야 합니다. 실행 중인 Slurm 작업에는 영향이 없습니다.
- 파일 서버가 응답하지 않아도 로그인하고 작업을 볼 수 있습니다. 다만 첫 로그인 때 홈 폴더를 만드는 서버에서는 로그인이 15초쯤 걸릴 수 있습니다.
- 서버의 마운트가 공유(`shared`) 상태여야 합니다. systemd로 부팅하는 서버는 기본으로 그렇습니다. `install.sh`는 공유 상태가 아니면 전달을 끄고 설치하며, 그러면 나중에 연결되는 홈 폴더가 보이지 않습니다. 다음 명령으로 확인하고, `private`이면 `sudo mount --make-rshared /`를 실행한 뒤 Docker를 다시 시작하고 `install.sh`를 다시 실행하세요. 이 명령은 재부팅하면 풀리므로 부팅할 때 실행되게 해 두어야 합니다.

```bash
findmnt -no PROPAGATION -T /home
```

개발 중 인증을 끄고 싶을 때만 다음 값을 사용할 수 있습니다.

```bash
export D_AQUILA_AUTH_MODE=disabled
```

운영 환경에서는 `disabled` 사용을 권장하지 않습니다.

## Docker 인증 주의사항

로그인 확인과 작업 실행은 `/host`로 연결한 서버의 파일 시스템 안에서 이루어집니다. 컨테이너는 root로 실행되고, `/etc/shadow`를 포함한 서버의 파일을 모두 읽을 수 있습니다. `/run`, `/proc`, `/sys`, `/dev`에서만 필요한 것이 하나씩 보입니다. 운영 보안 정책에 맞는지 반드시 검토하세요. 전체 설치에서 쓰기가 가능하게 연결하는 곳은 홈 폴더와, 로그인 실패 횟수를 적는 `/run/faillock`입니다. 컨테이너가 뜬 뒤에 서버에서 새로 연결된 저장소도 쓰기가 될 수 있습니다. 어느 경우든 사용자는 자기 계정의 권한만큼만 쓸 수 있습니다. 관제 전용에는 쓰는 기능이 없습니다. ([서버를 바꾸지 않습니다](#서버를-바꾸지-않습니다))

## 관리/설정

설치한 뒤에 바꿀 것은 모두 위쪽 메뉴의 `관리/설정`에 있습니다. 누르고, 고르고, 적으면 됩니다. 설정 파일이나 코드를 고칠 필요가 없습니다.

두 사람이 같은 화면을 함께 고쳐도 서로의 것을 지우지 않습니다. 둘이 다른 곳을 고쳤으면 둘 다 저장되고, 같은 곳을 고쳤으면 두 값을 나란히 보여 주고 어느 것을 쓸지 묻습니다. 3D 랙과 리포트의 설정도 같습니다.

| 화면 | 하는 일 |
| --- | --- |
| 점검 결과 | 노드, 저장소, 측정 프로그램, 센서, 버전, 보증, 알림, 변경 기록을 스스로 확인합니다. 문제가 있으면 이유와 바로 갈 곳을 보여 줍니다. Slurm에서 점검 시간을 잡아 둔 노드와 전기를 아끼려고 쉬는 노드는 문제로 세지 않습니다. |
| 버전 비교 | 버전이 다른 서버를 찾습니다. |
| 장비 보증 | 보증이 끝나는 날을 적어 둡니다. |
| 연결 | Slurm, Prometheus, Lustre 저장소, 로그인이 되는지 보여 줍니다. Prometheus와 Open OnDemand의 주소를 바꾸고, 지켜볼 서버, 저장소 장비, [스위치와 전원 장치](#스위치와-전원-장치)를 더하고 뺍니다. |
| 장애 알림 | 어디로, 무엇을 알릴지 차례로 정하고 시험해 봅니다. ([장애 알림](#장애-알림)) |
| 서비스 감시 | 웹 화면이나 포트가 답하는지, 정기 작업이 제때 끝나는지 지켜봅니다. ([서비스 감시](#서비스-감시)) |
| 사람과 권한 | 서버의 계정과 그룹에 역할을 줍니다. |
| 접속 암호화 | 비밀번호가 암호화되어 오가는지, 인증서가 언제까지인지 보여 줍니다. 브라우저의 경고를 없애는 파일도 여기에서 받습니다. ([접속 암호화](#접속-암호화)) |
| 이름과 위치 | 개요 화면과 알림에 나오는 이름을 적습니다. |
| 여러 클러스터 | 다른 클러스터의 소식을 여기서 받거나, 이 클러스터의 소식을 다른 D-aquila에 보냅니다. ([여러 클러스터](#여러-클러스터)) |
| 백업 | 모든 것의 사본을 내려받습니다. 매일 밤 만든 사본도 여기에 있습니다. ([백업](#백업)) |
| 작업 제출 | 전체 설치에만 있습니다. 작업이 쓸 수 있는 자원, 템플릿, 승인 요청입니다. ([작업 규칙](#작업-규칙)) |

- 설치한 뒤에는 `점검 결과`부터 보세요. 아직 정하지 않은 것도 여기에 나옵니다.
- 쓰지 않는 점검은 오른쪽 스위치로 끕니다. 예를 들어 서버의 전력을 볼 일이 없으면 `전원과 온도 센서`를 끕니다.
- 고친 내용은 `저장`을 눌러야 적용됩니다. 점검 스위치와 버전은 고르는 즉시 저장됩니다.
- 바꿀 권한이 없는 사람에게는 같은 화면이 보기 전용으로 나옵니다.
- 설정은 설치 폴더의 `generated/d-aquila-config.json`에 저장되고 업데이트해도 그대로 남습니다.
- 저장할 때마다 같은 폴더에 사본(`d-aquila-config.last.json`)을 남깁니다. 정전 등으로 설정 파일이 깨졌거나 없으면 사본으로 켜고 알림으로 알려 줍니다. 깨진 파일은 `d-aquila-config.broken.json`으로 남겨 둡니다.
- 저장 공간이 가득 차도 로그인과 알림은 됩니다. 그동안 남기지 못한 변경 기록은 공간이 생기면 한꺼번에 적습니다.

### 백업

매일 새벽 3시가 지나면 D-aquila가 아는 모든 것의 사본을 파일 하나로 만듭니다. 마지막 7개가 `/opt/d-aquila/generated/backups/`에 남고 root만 읽을 수 있습니다. 디스크에 자리가 부족하면 만들지 않고, 왜 못 만들었는지 `관리/설정`의 `백업`에 나옵니다. 기록 파일이 손상되어 사본에 넣지 못하면 알림으로 알려 주고, `백업`에도 어느 사본에 무엇이 빠졌는지 나옵니다. 모두 들어 있는 마지막 사본은 지우지 않습니다. 관리자는 그 화면에서 `사본 내려받기`로 언제든 새로 만들어 받을 수 있습니다.

| 들어 있는 것 | 들어 있지 않은 것 |
| --- | --- |
| 설정, 랙 배치, 장비 보증, 사람과 권한, 장애 알림과 받는 곳, 여러 클러스터의 연결, 그래프와 리포트의 기록, 의견, 보관한 점검 보고서와 인수인계서, 변경 기록, D-aquila에서 제출한 작업의 기록 | Prometheus가 모은 값, HTTPS 인증서의 키, 서버의 계정, `/etc`에 적은 관리 보드(BMC)의 비밀번호, 설치 폴더의 `.env` |

**이 파일에는 메일 계정, 저장소 장비, 스위치와 전원 장치의 비밀번호가 들어 있습니다.** 비밀번호처럼 다루세요.

사본은 이 서버의 디스크에만 있으므로 디스크가 고장 나면 함께 사라집니다. 다른 서버의 저장소를 연결(마운트)해 두고 그 안의 폴더를 정하면, 밤에 만든 사본을 그곳에도 둡니다.

```bash
sudo D_AQUILA_COPY_DIR=/mnt/backup/d-aquila bash scripts/install.sh
```

- 이 서버의 타이머(`d-aquila-copy.timer`)가 한 시간마다 새 사본이 있는지 보고 옮깁니다. 옮긴 뒤 다시 읽어 원본과 같은지 확인하고, 마지막 14개를 남깁니다. 스스로 옮긴 파일만 지우므로 여러 서버의 D-aquila가 한 폴더를 써도 됩니다.
- 폴더는 미리 만들어 두어야 하고, 이 서버의 root가 쓸 수 있어야 합니다. NFS 서버가 root의 권한을 막아 두었으면(`root_squash`) 설치 프로그램이 알려 줍니다. 여러 사람이 여는 폴더에는 두지 마세요.
- 폴더에 `.d-aquila-copies`라는 파일을 하나 만들어 둡니다. 이 파일이 보이지 않으면 저장소가 연결되지 않은 것으로 보고 쓰지 않습니다. 지우지 마세요.
- 정한 폴더가 D-aquila와 같은 디스크에 있으면(`/`와 `/home`처럼 나누어 쓰는 경우도) 설치 프로그램과 `백업` 화면이 알려 줍니다. 디스크가 고장 나면 함께 사라지기 때문입니다.
- 이틀 밤을 이어서 옮기지 못하면 [장애 알림](#장애-알림)으로 알려 드립니다. 이유는 `관리/설정`의 `백업`에 나옵니다.
- 그만두려면 `D_AQUILA_COPY_DIR=off`로 실행합니다. 이미 옮긴 사본은 그대로 남습니다. D-aquila를 이 서버에서 아예 지울 때도 먼저 이렇게 실행하거나, 다음으로 타이머를 지우세요.

```bash
sudo systemctl disable --now d-aquila-copy.timer
sudo rm -f /etc/systemd/system/d-aquila-copy.timer /etc/systemd/system/d-aquila-copy.service
```

사본으로 되살리거나 새 서버로 옮길 때는, 그 서버에 D-aquila를 먼저 설치하고 사본을 옮긴 뒤 실행합니다.

```bash
sudo bash scripts/install.sh --restore d-aquila-20261225-030512-night.tar.gz
```

- 파일이 온전한지, 더 새 버전에서 만든 것은 아닌지, 자리가 있는지 먼저 확인합니다. 하나라도 아니면 아무것도 바꾸지 않습니다. D-aquila의 사본에 들어가지 않는 파일이 섞여 있으면 그 파일은 빼고 이름을 알려 줍니다.
- 되살리기 전의 내용도 사본으로 남기고, 그때로 돌아가는 명령을 알려 줍니다.
- 되살리는 도중에 서버가 꺼져도 D-aquila가 다시 켜질 때 마저 끝냅니다.
- 옮긴 뒤에는 이전 서버의 D-aquila를 끄세요. 둘 다 켜 두면 알림과 [다른 D-aquila에 보내는 소식](#여러-클러스터)이 두 번 나갑니다.
- 다른 곳에 옮겨 둔 사본도 이름을 바꾸지 않고 그대로 씁니다. 새 서버에서는 `D_AQUILA_COPY_DIR`을 다시 정해야 합니다.

이전 버전의 관리자 화면에 있던 전원 프로파일과 자동화 액션은 저장만 되고 실제로 하는 일이 없어서 없앴습니다.

### 버전 비교

커널, 운영체제, GPU 드라이버, Slurm은 모든 서버끼리, BIOS와 BMC는 같은 모델끼리 비교합니다. 가장 많은 서버가 쓰는 버전을 맞는 것으로 보며, 다른 버전을 맞는 것으로 고를 수도 있습니다. D-aquila는 비교만 하고 서버의 버전을 바꾸지 않습니다.

Lustre 저장소 서버의 커널과 운영체제는 저장소 서버끼리만 비교합니다. Lustre에 맞춘 커널을 따로 쓰는 일이 많기 때문입니다.

커널, 운영체제, BIOS는 node_exporter에서, GPU 드라이버는 GPU 측정 프로그램에서, BMC는 IPMI exporter에서 읽습니다. 값을 받지 못한 것은 비교하지 않습니다.

### 장비 보증

보증이 끝나는 날을 적어 두면 90일 전부터 `점검 결과`에 나옵니다. 서버와 저장소는 찾는 대로 저절로 목록에 들어옵니다. Lustre 저장소 서버, 디스크 상자, ME5 같은 저장소 장비는 `저장소`에, 스위치와 UPS, 랙 전원 장치는 `스위치와 전원 장치`에 따로 모여 있습니다. 같은 모델은 날짜를 한 번만 적으면 되고, 다르면 한 대씩 따로 적습니다. 스위치처럼 저절로 들어오지 않는 장비는 이름을 적어 더합니다.

[장애 알림](#장애-알림)이 켜져 있으면 끝나기 90일, 30일, 7일 전과 끝나는 날 아침 9시에 메일로도 알려 드립니다. 그 시간에 보내지 못했으면 저녁 6시까지, 그다음에는 다음 날 아침에 보냅니다. 그날 해당하는 장비를 한 통에 모아 서비스 태그와 함께 적습니다. 급한 일이 아니므로 `급한 장애만` 받는 곳에는 보내지 않습니다. 새 날짜를 적으면 그 날짜에 맞춰 다시 알려 드립니다. 적을 때 이미 90일이 남지 않았으면 다음 날 아침에 바로 알려 드립니다.

### 사람과 권한

서버에 있는 계정이나 그룹의 이름을 적고 역할을 고릅니다. 비밀번호는 서버의 것을 그대로 씁니다.

| 역할 | 처음에 할 수 있는 일 |
| --- | --- |
| 관리자 | 모든 것을 보고, 모든 설정을 바꿉니다. |
| 운영자 | 로그, 전력, 관리/설정까지 봅니다. 지켜볼 서버와 클러스터 이름을 바꿉니다. 전체 설치에서는 작업을 제출하고, 다른 사람의 작업을 멈추고, 템플릿을 만들고, 승인합니다. |
| 보기 전용 | 로그, 전력, 관리/설정까지 보지만 바꾸지 못합니다. 작업을 제출할 수도 없습니다. |
| 그 밖의 계정 | 역할을 받지 않은 모든 계정입니다. 서버 상태, 그래프, 작업, 3D 랙을 봅니다. 전체 설치에서는 본인 작업을 제출하고 파일을 다룹니다. 관제 전용에는 `D_AQUILA_LOGIN=everyone`으로 설치했을 때만 들어옵니다. |

- 역할마다 할 수 있는 일은 `역할마다 할 수 있는 일 바꾸기`를 열어 칸을 누르면 바뀝니다.
- `root`와 `wheel` 그룹은 처음부터 관리자입니다. 관제 전용에서는 `sudo` 그룹도 그렇습니다.
- 설치할 때 정한 관리자(`D_AQUILA_ADMIN_USERS`, `D_AQUILA_ADMIN_GROUPS`)는 화면에서 뺄 수 없습니다. 잘못 눌러 아무도 들어오지 못하게 되는 일을 막습니다.
- 아주 오래된 버전에서는 역할이 없는 계정이 보기 전용이었습니다. 그때 권한을 저장한 서버는 업데이트해도 일반 사용자의 제출을 막아 둔 그대로입니다. 열려면 같은 표에서 `작업 제출하기`의 `그 밖의 계정` 칸을 켜세요.

### 이름과 위치

개요 화면과 알림에 나오는 클러스터 이름과 장소입니다. 비워 두면 전체 설치에서는 공인 IP로 추정한 도시가 나옵니다. 데이터센터나 통신사의 위치일 수 있으므로 직접 적는 것이 좋습니다. 관제 전용은 인터넷에 묻지 않습니다.

추정을 끄려면 설치 폴더의 `.env`에 다음 줄을 넣고 `install.sh`를 다시 실행하세요.

```text
D_AQUILA_SITE_AUTO=false
```

## Prometheus

기본 Prometheus URL은 다음과 같습니다.

```text
http://localhost:9090
```

관제 전용에서는 있는 Prometheus를 읽기만 합니다. 설정을 바꾸지 않습니다. 아래의 D-aquila용 Prometheus와 `지켜볼 서버`는 `D_AQUILA_COLLECT=true`일 때만 있습니다.

이미 쓰고 있는 Prometheus가 `localhost:9090`에 있으면 D-aquila가 스스로 찾아서 씁니다. 이때 D-aquila용 Prometheus는 켜지 않습니다. Docker로 실행 중인 Prometheus도 서버의 `9090` 포트로 열려 있으면 똑같이 찾습니다.

Rocky Linux에서는 관리 도구 Cockpit이 `9090` 포트를 쓰는 경우가 많습니다. `install.sh`는 그 포트에서 실제로 Prometheus가 답하는지 확인하고, 다른 프로그램이 쓰고 있으면 D-aquila용 Prometheus를 `9091`부터 비어 있는 포트로 띄웁니다. D-aquila의 주소도 함께 맞춥니다. 원하는 포트가 있으면 `D_AQUILA_PROMETHEUS_URL=http://localhost:<포트>`로 정하세요.

다른 서버의 Prometheus를 쓰려면 설치할 때 주소를 정합니다.

```bash
sudo D_AQUILA_PROMETHEUS_URL=http://<prometheus-host>:9090 bash scripts/install.sh
```

설치한 뒤에는 `관리/설정`의 `연결`에서 바꿉니다. 답하는 주소만 저장하므로 잘못 적어도 관제가 끊기지 않습니다.

쓰고 있는 Prometheus가 없으면 D-aquila용 Prometheus를 Docker Compose로 함께 켤 수 있습니다. 이미 쓰는 Prometheus가 있으면 그것을 건드리지 않도록 D-aquila용 Prometheus는 켜지 않습니다.

```bash
sudo D_AQUILA_BUNDLED_PROMETHEUS=true bash scripts/install.sh
```

D-aquila용 Prometheus는 측정값을 15일 동안 보관하고, 디스크를 가득 채우지 않도록 크기에도 한도를 둡니다. 한도는 설치할 때 남은 공간을 보고 한 번 정해 `.env`에 적어 둡니다. 이미 보관하고 있던 값이 더 많거나 오래됐으면 그보다 넉넉하게 정하므로, 업데이트 때문에 지워지는 값은 없습니다. 공간을 잴 수 없으면 크기 한도를 두지 않습니다. 직접 `docker-compose.yml`에서 한도를 늘려 두었어도 업데이트가 `.env`에 옮겨 적고, `--back`으로 이전 버전에 돌아가도 지금의 한도를 그대로 씁니다. 정한 한도는 설치가 끝날 때 나오고, 지금 얼마나 쓰는지는 `관리/설정`의 `연결`에 나옵니다. 바꾸려면 다음처럼 실행하세요. 줄이면 한도를 넘는 값이 오래된 것부터 지워지고, 다시 가져올 수 없습니다.

```bash
sudo D_AQUILA_PROMETHEUS_DAYS=60 D_AQUILA_PROMETHEUS_MOST=100GB bash scripts/install.sh
```

크기 한도를 두지 않으려면 `D_AQUILA_PROMETHEUS_MOST=0`으로 적습니다.

D-aquila용 Prometheus에는 로그인이 없으므로 이 서버 안에서만 접속할 수 있습니다. 2026년 12월 24일 이전의 전체 설치에서는 모든 PC에서 접속할 수 있었고, 업데이트하면 닫힙니다. Grafana처럼 다른 서버의 프로그램이 읽고 있었다면 다시 여세요. 한 번 정하면 업데이트해도 유지됩니다.

```bash
sudo D_AQUILA_PROMETHEUS_BIND=0.0.0.0 bash scripts/install.sh
```

읽는 Prometheus는 버전 2와 3 모두 됩니다. D-aquila용 Prometheus는 2026년 12월 25일부터 3.17.0입니다. 업데이트하면 2.55.1에서 바뀌고, 모아 둔 기록은 그대로 이어집니다. `sudo bash scripts/install.sh --back`으로 이전 버전의 D-aquila로 돌아가면 Prometheus도 기록을 그대로 둔 채 함께 돌아갑니다.

### 지켜볼 서버

D-aquila가 켠 Prometheus를 쓰면 값을 모을 서버의 목록을 D-aquila가 스스로 맞춥니다. 다시 시작할 필요도 없습니다.

- Slurm에 노드를 더하면 1분 안에 들어오고, Slurm에서 빼면 1분 안에 빠집니다. GPU가 있는 노드는 GPU 값도 모읍니다. Slurm이 답하지 않는 동안에는 목록을 그대로 둡니다.
- 이 서버에 연결된 Lustre 저장소의 서버도 같습니다.
- 값은 그 서버에 exporter가 있어야 옵니다. 없는 서버의 이름은 그래프 화면과 `관리/설정`의 `연결`에 나오고, `연결`에는 복사해서 실행할 설치 명령도 있습니다. ([이름을 적은 서버에만 설치](#이름을-적은-서버에만-설치))
- 이름은 이 서버의 `/etc/hosts`에서 먼저 찾습니다. 새 노드의 주소를 그 파일에 적으면 바로 쓰입니다.

다른 서버는 `관리/설정`의 `연결`에서 더하고 뺍니다. 이름이나 IP 주소만 적으면 되고, 30초쯤 뒤에 반영됩니다. `gpu[01-20], nas1`처럼 여러 대를 한 번에 적을 수 있습니다. 저장하기 전에 몇 대인지 보여 줍니다.

- 직접 더한 서버는 업데이트해도 남습니다.
- 저절로 들어온 서버를 빼면 다시 넣을 때까지 빠져 있습니다. 업데이트해도 그대로입니다.
- 원래 쓰던 Prometheus를 읽고 있으면 이 목록은 쓰이지 않습니다. 지켜볼 서버는 그 Prometheus의 설정 파일에서 바꾸세요. 화면에도 그렇게 나옵니다.

## 지금 문제가 있는지 보기

모든 화면의 제목 옆에 `모두 정상` 또는 `확인할 것 3`이 색과 함께 나옵니다. 누르면 목록으로 갑니다. 같은 수가 메뉴의 `장애`와 브라우저 탭의 제목에도 나오고, 탭의 그림에는 급한 장애가 있으면 빨간 점, 다른 문제만 있으면 노란 점이 붙습니다. 로그아웃하면 모두 사라집니다. 목록은 [장애 알림](#장애-알림)과 같은 것을 말합니다. 그래서 메일로 장애가 왔는데 화면은 정상이라고 하는 일이 없습니다.

- 줄마다 무엇이 언제부터 잘못됐는지, 무엇부터 확인할지가 나옵니다. 누르면 그 노드, 랙의 그 디스크, 그 서버의 부품처럼 자세히 볼 수 있는 화면이 열립니다.
- 급한 장애가 빨간색으로 맨 위에 옵니다. 방금 시작해서 아직 알리지 않은 것은 `방금 시작, 계속되는지 보는 중`이라고 나옵니다.
- 한 서버나 디스크 상자에서 같은 종류의 장애가 여럿이면 한 줄로 모읍니다.
- 랙 하나가 정전된 때처럼 같은 종류의 장애가 5분 안에 잇따라 10건 이상 생기면 `서버 꺼짐 200건`처럼 한 줄로 나옵니다. 누르면 하나씩 펼쳐지고, 맡거나 알림을 멈추거나 보고서를 쓰는 일은 장애마다 따로 합니다. 찾기와 고르기는 묶인 장애도 하나씩 찾습니다. 장애의 수와 보내는 알림은 그대로입니다.
- 장애 알림에는 없는 것도 함께 나옵니다. 알림 기준에 10% 안으로 다가온 저장 공간, 측정 프로그램이 없는 서버, 기다리는 작업입니다.
- D-aquila가 막 시작했거나 5분 넘게 클러스터를 살펴보지 못했으면 정상이라고 하지 않고 그 사실을 적습니다.
- 일반 사용자에게는 작업과 파일에 지장을 주는 문제만 나옵니다.

메뉴의 `장애`에는 지금 있는 장애와 그 아래에 끝난 장애가 모두 나옵니다. 관리자, 운영자, 보기 전용 계정이 볼 수 있고, 장애를 맡거나 알림을 멈추는 것은 관리자와 운영자만 할 수 있습니다. 서버나 장애 이름으로 찾고, 종류, 서버, 급한 장애, 지금 있는 것과 끝난 것으로 고릅니다. 끝난 장애를 누르거나 지금 있는 장애의 `보고서 쓰기`를 누르면 [장애 보고서](#장애-보고서)가 열립니다. 알림을 멈춘 곳, Slurm의 계획된 점검, [점검 일정](#점검-일정)은 맨 위에 나옵니다.

노드의 상태는 `새 작업을 받지 않음`처럼 쉬운 말로 나옵니다. Slurm이 알려 준 원래 상태는 노드 카드의 상태에 마우스를 올리면 보입니다.

## 벽에 거는 화면

개요의 입체 그림에서 `크게 보기`를 누르면 그림이 화면을 가득 채웁니다. 아래에는 지금 정상인지, 무엇이 언제부터 잘못됐는지(급한 것부터 다섯 가지), 중요한 숫자가 멀리서도 읽히는 크기로 나옵니다. `Esc`를 누르면 원래대로 돌아갑니다.

- TV에 연결한 PC에서는 주소 끝에 `#wall`을 붙여 여세요. 예: `https://192.0.2.10:8443/#wall`. 로그인하면 바로 이 화면이 열리고, D-aquila를 업데이트해도 다시 이 화면으로 돌아옵니다.
- 1분 넘게 새 값이 오지 않으면 그림이 어두워지고 `14:02부터 새 값이 오지 않습니다`라고 나옵니다. 멈춘 화면을 정상으로 잘못 보는 일이 없습니다.
- HTTPS로 열면 화면이 저절로 꺼지지 않습니다. HTTP로 열었으면 그 PC의 화면 보호기와 절전을 꺼 두세요.
- 버튼은 마우스를 움직이거나 키를 누를 때만 보입니다.
- 로그인은 8시간 동안 이어집니다. 그 뒤에는 그 PC에서 다시 로그인해야 합니다. 벽에 거는 PC에는 `보기 전용` 계정을 쓰세요.

## 화면의 주소

화면마다 주소가 있습니다. 브라우저의 `뒤로`와 `앞으로`, 새로 고침, 즐겨찾기를 쓸 수 있고, 주소를 동료에게 보내면 로그인한 뒤 같은 화면이 열립니다.

| 주소 끝 | 열리는 화면 |
| --- | --- |
| `#troubles` | 장애 |
| `#server/서버이름` | [그 서버의 모든 것](#서버-한-대의-모든-것) |
| `#hardware/parts/서버이름` | 그 서버의 부품 |
| `#settings/alarms` | 관리/설정의 장애 알림 |
| `#report/check` | 점검 보고서 |
| `#report/handover` | 인수인계서 |

- 창이 열려 있으면 `뒤로`는 그 창부터 닫습니다. 저장하지 않은 것이 있으면 먼저 묻습니다.
- 볼 권한이 없거나 이 설치에 없는 화면의 주소를 열면 첫 화면이 열리고 그 사실이 나옵니다.

## 찾기

맨 위의 검색 칸은 어느 화면에서나 쓸 수 있습니다. 첫 글자부터 아래에 찾은 것이 나옵니다.

| 찾는 것 | 무엇으로 | 고르면 |
| --- | --- | --- |
| 서버 | 이름, D-aquila에서 붙인 이름, 주소, 일련번호 | [그 서버의 화면](#서버-한-대의-모든-것)으로 |
| 스위치와 전원 장치 | 이름, 종류, 모델, 주소, 일련번호 | `하드웨어` 화면의 그 장비로 |
| 작업 | 번호, 이름, 사용자, 노드 | `작업` 화면에서 그 줄로 |
| 사용자 | 계정 이름 | 그 사람의 작업 목록으로 |
| 화면 | 화면의 이름 | 그 화면으로 |

- 위아래 화살표와 Enter로 고르고, Esc로 닫습니다.
- `노드`와 `작업` 화면에서는 아래 목록도 함께 줄어듭니다. `모두 보기`를 누르면 다시 모두 나옵니다.
- 일련번호는 `하드웨어`의 `부품과 펌웨어`를 한 번 연 뒤부터 찾습니다.
- 볼 권한이 없는 것은 나오지 않습니다.

## 그래프

개요, 리소스, 그래프, 노드, 전력/온도 화면의 위쪽에서 새 값이 들어오는 간격을 고릅니다. 고른 간격은 그 브라우저가 기억합니다.

| 버튼 | 그래프에 보이는 시간 |
| --- | --- |
| 1초 | 최근 2분 |
| 5초 (처음) | 최근 10분 |
| 10초 | 최근 20분 |
| 1시간 | 최근 1시간. 15초마다 새 값이 들어오고, 끌어서 확대할 수 있음 |

1초, 5초, 10초로 보는 동안에는 D-aquila가 각 서버의 node_exporter에 그 간격으로 직접 묻습니다. 아무도 보지 않으면 묻지 않습니다. 할당량, 작업 수, GPU, 전력처럼 다른 곳에서 오는 값은 그 값이 새로 나올 때 바뀝니다. 저장소 사용률 추이는 천천히 변하므로 최근 30일을 보여 줍니다. [지난 기록](#지난-기록)을 볼 때는 고른 기간이 나옵니다.

- 그래프에 마우스를 올리면 그 시각의 값이 나오고, 다른 그래프에도 같은 시각이 표시됩니다. 키보드로는 그래프를 고른 뒤 좌우 화살표를 씁니다.
- `1시간`에서는 끌어서 구간을 고르면 확대됩니다. 두 번 누르면 돌아옵니다.
- 아래 목록에서 항목을 누르면 그 항목만 봅니다.
- 노드 지도에서는 한 칸이 서버 한 대입니다. 누르면 노드 화면에서 그 서버를 찾아 줍니다.
- `가동 중인 노드`에는 답이 두 줄 있습니다. `Slurm`은 작업을 돌릴 수 있는 노드가 모두 정상인지, `서버`는 서버가 실제로 켜져 있는지와 켜진 지 얼마나 됐는지입니다. 서버는 켜져 있는데 Slurm만 멈춘 노드는 `Slurm에서만 꺼짐`이라고 나옵니다. 켜진 시간은 node_exporter가 알려 주고, 없는 노드는 Slurm이 아는 부팅 시각으로 셉니다.
- `리소스` 화면은 D-aquila가 설치된 서버 한 대의 값이고, 맨 위에 그 서버의 이름이 나옵니다. 다른 서버의 값은 `노드`와 `그래프`에 있습니다.
- 값이 작으면 눈금을 줄여 그리고 아래에 `눈금 0–5%`처럼 적습니다. 그래서 거의 쉬는 서버에서도 움직임이 보입니다.

### 지난 기록

간격 버튼 옆의 `지난 기록`을 누르면 하루, 일주일, 한 달, 석 달을 고르거나 날짜와 시각을 적을 수 있습니다. 시각을 적으면 그 앞뒤로 한 시간이 나옵니다. 90일 전까지 볼 수 있습니다.

- 지난 기록을 보는 동안에는 언제부터 언제까지인지가 맨 위의 줄에 나옵니다. `‹ 이전`과 `다음 ›`은 같은 길이만큼 옮기고, `지금 그래프 보기`나 간격 버튼을 누르면 지금으로 돌아옵니다. 이 선택은 브라우저가 기억하지 않습니다.
- 그래프만 그때의 것입니다. 위쪽의 큰 숫자, 노드 지도, 목록처럼 `지금` 표시가 있는 곳은 지금의 값입니다.
- 그 기간의 장애가 막대로 나옵니다. 누르면 그때의 그래프가 나옵니다. 장애 기록은 `로그, 전력/온도, 관리/설정 보기` 권한이 있는 사람에게만 보입니다.
- 알림의 `그때의 그래프`, `로그`의 `그때의 그래프 보기`, `리포트`와 장애 보고서의 시작 시각으로도 갈 수 있습니다. 붉은 점선이 그때입니다.
- 한 점이 1분보다 길면 선은 평균이고, 그 위의 옅은 선이 가장 높았던 값입니다. 온도는 늘 가장 높았던 값입니다. 이틀이 지난 기록은 5분 평균이어서, 그 가운데 가장 높은 값입니다. 기록이 없는 시간은 비어 있고, 기록이 언제부터 있는지도 나옵니다.
- 서버 한 대씩의 값은 이틀까지는 Prometheus에서, 그보다 긴 기간은 D-aquila가 3년 동안 보관하는 한 시간 기록에서 읽습니다. Prometheus가 잊은 날도 한 시간 기록으로 채우고, 두 기록이 만나는 곳은 한 시간까지 비어 있을 수 있습니다. D-aquila가 꺼져 있던 시간은 이틀보다 긴 기간에서는 비어 있다가, 그날이 지나면 Prometheus의 기록으로 채워집니다. GPU 전력만은 한 시간 기록에 없어서 Prometheus가 보관하는 동안(따로 정하지 않았으면 15일)만 나옵니다.

### 값을 기록하는 방법

클러스터와 이 서버의 값, 서버의 전력, 저장소 사용률은 D-aquila가 15초마다 직접 기록합니다. 그래서 이 그래프들은 Prometheus가 없어도 나옵니다. 다른 서버의 값을 모으던 Prometheus가 멈추면, 그동안 이 서버만의 값을 클러스터 전체의 값으로 적지 않고 비워 둡니다. 전력의 합은 평소에 재던 서버의 3분의 1 넘게 답하지 않을 때 비워 두고, 운영 리포트도 그 시간을 모르는 시간으로 셉니다. 노드의 값이 아직 없으면 이 서버의 값을 `CPU (이 서버)`처럼 적어 보여 줍니다. 15초 값은 2일, 5분 평균은 92일, 한 시간 평균은 3년 보관하고 오래된 값은 지웁니다. 기록은 설치 폴더의 `generated/metrics.sqlite3`에 있으며 약 30MB까지 커집니다. 서버의 전력은 400대까지 한 대씩 따로 남기며, 300대이면 약 100MB가 됩니다. 400대가 넘으면 몇 대 가운데 몇 대인지 화면에 나옵니다.

같은 값은 어느 화면에서나 같게 셉니다. 개요, 그래프, 노드, 랙, 라이브 화면, 리포트, 엑셀, 다른 클러스터로 보내는 값이 모두 그렇습니다.

- 클러스터의 CPU, 메모리, GPU 사용률은 Slurm 노드의 평균입니다. 코어, 메모리, GPU가 많은 노드가 그만큼 크게 셉니다. 로그인 서버와 저장소 서버는 평균에서 빠지고, Slurm이 없으면 모든 서버의 평균입니다.
- CPU가 디스크를 기다리는 시간(iowait)은 쉬는 시간으로 셉니다.
- 전체 코어와 GPU의 수에는 꺼진 서버도 들어갑니다. 메모리를 얼마나 썼는지는 답하는 서버만 알 수 있어서, 답하지 않는 서버가 있으면 `답하는 서버만`이라고 적습니다.
- 한 서버를 여러 수집 작업이 지켜봐도 한 번만 셉니다. 다른 클러스터의 같은 이름 서버는 `node01@beta`처럼 따로 나옵니다.
- 모르는 값은 0이 아니라 빈칸으로 둡니다.
- 답이 늦으면 마지막 값을 `1분 전 값`처럼 언제 것인지와 함께 보여 줍니다. 5분이 지나면 `–`와 이유를 적습니다.
- Slurm이 없는 클러스터에서는 작업, 할당, 노드 상태처럼 Slurm만 아는 것이 화면과 리포트에 나오지 않습니다. 그 자리에는 GPU를 실제로 얼마나 쓰는지가 나옵니다.

노드별 추이에는 Prometheus가 지켜보는 서버가 나옵니다. CPU, 메모리, 네트워크에는 node_exporter가, GPU에는 [GPU 측정 프로그램](#gpu-측정-프로그램)이 필요합니다. 한 서버에 제조사가 다른 GPU가 함께 있으면 모든 GPU를 합쳐 한 줄로 그립니다.

### 라이브 클러스터

개요 맨 위의 입체 그림은 장식이 아니라 지금의 클러스터입니다. 제목 옆에서 깜박이는 붉은 점은 지금 값을 받고 있다는 뜻입니다. 서버와 연결이 끊기면 회색으로 바뀝니다.

- 기둥 하나가 노드 한 대이고, 높이가 CPU 사용률입니다. 색은 노드 지도와 같은 상태 색이며, 점검이 필요하거나 꺼진 노드에서는 빛이 솟습니다.
- 보라색 기둥은 [Lustre 저장소](#lustre-저장소)의 서버입니다. 높이는 그 서버가 맡은 디스크의 사용률입니다.
- GPU 수는 카드의 수입니다. Slurm은 MIG로 나눈 조각을 하나씩 GPU로 세지만, D-aquila는 서버의 GPU와 쓰는 GPU를 카드로 바꿔서 셉니다. 카드 2장을 14조각으로 나누고 그중 7조각을 쓰면 '1 / 2'로 나옵니다. 작업마다 적힌 GPU 수, 작업을 제출할 때 보이는 빈 GPU, 리포트의 GPU 시간은 Slurm이 세는 대로 조각 하나를 1로 셉니다.
- 기둥 위의 불빛은 그 노드의 GPU입니다. 할당된 GPU만 밝습니다. Slurm이 없으면 지금 쓰고 있는 GPU가 밝습니다.
- 가운데의 코어와 기둥은 빛의 신호를 서로 주고받습니다. 위쪽 길은 코어에서 기둥으로, 아래쪽 길은 기둥에서 코어로 갑니다. 노드에서는 신호 한 쌍이 실행 중인 작업 하나입니다. 많이 쓰는 기둥일수록 신호가 많고 빠릅니다.
- 코어를 두른 고리는 계기판입니다. 노드에서는 할당된 CPU와 GPU를, 자원에서는 자원마다 사용률을 한 바퀴를 100%로 해서 보여 줍니다. 코어는 한가하면 짙은 파랑이고, 바쁠수록 밝아집니다.
- 코어 둘레를 도는 노란 빛은 대기 중인 작업입니다.
- 관리자는 `이름 바꾸기`를 누른 뒤 서버를 눌러 [화면에 보이는 이름](#서버-이름-바꾸기)을 정합니다.
- 마우스를 올리면 노드의 값이 나오고, 누르면 그 노드로 갑니다. 끌면 돌아가고, 두 번 누르면 처음 방향으로 돌아옵니다.
- `노드 / 자원` 버튼으로 노드별 기둥과 CPU, 메모리, 디스크, GPU, 네트워크 기둥을 바꿔 봅니다. 고른 화면은 그 브라우저에 기억됩니다. 고르기 전에는 노드가 두 대 이상이면 노드를, 한 대면 자원을 보여 줍니다.
- 자원에서 CPU와 메모리는 클러스터 전체의 값입니다. 노드에 node_exporter가 없으면 이 서버의 값이고, 디스크는 언제나 이 서버의 것입니다.
- 네트워크 기둥의 높이는 연결된 네트워크 카드의 회선 속도에 비해 지금 얼마나 쓰는지입니다. 회선 속도를 알 수 없으면 최근 최고치와 비교합니다. 보내는 속도는 코어에서 나가는 신호로, 받는 속도는 코어로 들어오는 신호로 나타납니다. 실제 카드와 InfiniBand 포트만 세므로 본딩, 브리지, 컨테이너의 가상 카드가 두 번 더해지지 않습니다.
- Slurm이 없고 지켜보는 다른 서버도 없으면 버튼 없이 이 서버의 자원만 보여 줍니다.

`움직임 멈춤`을 누르면 모든 화면의 움직임이 멈추고 값만 바뀝니다. 버튼은 `움직임 시작`으로 바뀌고, 누르면 다시 움직입니다. 운영체제에서 움직임을 줄이도록 설정한 PC에서는 처음부터 멈춰 있습니다. 필요한 파일은 모두 들어 있어서 인터넷이 없어도 됩니다.

PC가 느리면 입체 그림이 끊기지 않도록 다음 순서로 알아서 줄입니다. 찾은 단계는 그 브라우저가 기억하고, 여유가 생기면 다시 올려 봅니다.

1. 그림 주변의 효과(떠다니는 빛, 카드 테두리, 그래프 위의 빛)를 쉽니다. 입체 그림은 그대로입니다.
2. 입체 그림을 초당 30장으로 줄입니다.
3. 입체 그림의 선명도를 80%, 60%로 낮춥니다.
4. 그래도 느리면 초당 20장으로 줄이고, 마지막에는 잠시 멈춘 그림을 보여 줍니다. 얼마 뒤 스스로 다시 움직여 보고, `움직임 시작`을 누르면 기다리지 않고 바로 해 봅니다.

`움직임 멈춤` 버튼에 마우스를 올리면 지금 초당 몇 장을 그리는지, 선명도와 그래픽카드 이름이 나옵니다. 브라우저 설정에서 그래픽 가속이 꺼져 있거나 원격 데스크톱 안에서 열면, 브라우저가 그래픽카드를 쓰지 못해 처음부터 멈춘 그림이 나올 수 있습니다.

## Lustre 저장소

D-aquila가 설치된 서버에 Lustre가 연결(마운트)되어 있으면, 저장소와 그 뒤에 있는 서버(MGS, MDS, OSS)를 스스로 찾습니다. 정하거나 설치할 것은 없습니다. 이 서버의 `lctl` 명령으로 묻습니다.

- 개요 화면에 저장소마다 얼마나 찼는지와 서버마다의 상태가 나옵니다. NFS처럼 여러 서버가 함께 쓰는 다른 저장소도 여기에 나옵니다. 저장소가 없는 서버에서는 이 칸이 보이지 않습니다.
- 지금 속도로 180일 안에 가득 찰 저장소에는 `이 속도면 약 40일 뒤에 가득 찹니다`라고 나옵니다. 리포트와 같은 계산이고, 7일 넘게 기록이 쌓여야 나옵니다.
- 저장소 서버는 노드 지도, 노드 목록, 라이브 클러스터, 3D 랙에도 나옵니다. 맡은 디스크(MDT, OST)와 그 사용률, Lustre 버전도 함께 보여 줍니다.
- CPU, 메모리, 네트워크까지 보려면 저장소 서버에 node_exporter를 설치하세요. ([이름을 적은 서버에만 설치](#이름을-적은-서버에만-설치))
- 서버 이름은 이 서버의 `/etc/hosts`에서 찾고, 없으면 DNS에 묻습니다. Lustre가 이름 없는 전용 망을 쓰면 `/etc/hosts`에서 IP의 끝 번호가 같고 이름이 맡은 일과도 맞는 서버를 찾습니다. (MDS는 `mds01`처럼 `mds`나 `mgs`, OSS는 `oss`나 `ost`가 든 이름) 그래도 모르면 IP로 나옵니다.
- 사용률도 그 이름의 주소로 수집합니다. 그래서 exporter는 `deploy mds01`처럼 이름으로 설치하세요. IP로 설치했다면 이름으로 한 번 더 실행하세요. 서버의 방화벽은 설치할 때 접속한 쪽에만 열립니다.
- autofs로 연결하는 저장소는 누군가 처음 쓴 뒤부터 나옵니다. 바로 보려면 그 폴더를 `ls`로 한 번 여세요.

| 상태 | 뜻 |
| --- | --- |
| 연결됨 | 답하고 있습니다. |
| 다시 연결하는 중 | 서버가 돌아와서 Lustre가 연결을 되살리고 있습니다. 끝나면 멈춰 있던 작업이 이어집니다. |
| 일부만 응답 | 맡은 디스크 가운데 답하지 않는 것이 있습니다. |
| 응답 없음 | 서버가 답하지 않습니다. 여기에 있는 파일을 쓰는 작업은 다시 답할 때까지 멈춥니다. |
| 예비 서버 | 다른 서버가 멈추면 그 디스크를 대신 맡을 서버입니다. |
| 쉬는 중 | autofs로 연결하는 저장소를 아무도 쓰지 않고 있습니다. |
| 확인 안 됨 | 저장소가 이 서버에서 끊겨 있어 알 수 없습니다. |

한 번 본 저장소는 기억합니다. 이 서버에서 연결이 끊기면 장애로 알립니다. 이제 쓰지 않는 저장소라면 연결을 푼 뒤 `관리/설정`의 `연결`에서 지우세요. 저장소의 파일은 그대로입니다.

저장소가 연결되지 않은 서버에 D-aquila를 설치하면 저장소를 찾을 수 없습니다. 그럴 때는 저장소 서버를 [지켜볼 서버](#지켜볼-서버)에 직접 더하면 다른 서버처럼 나옵니다. Lustre를 D-aquila보다 나중에 설치했다면 `sudo bash scripts/install.sh`를 한 번 더 실행하세요.

## 디스크와 저장소 장비

하드웨어 화면의 랙에 디스크가 한 칸씩 보입니다. 디스크가 고장 나면 그 디스크만 붉게 보이고, `확인할 디스크` 목록에 어느 장비의 몇 번 슬롯인지 나옵니다. 장비를 누르면 앞에서 본 디스크가 펼쳐지고, 디스크를 누르면 크기, 모델, 일련번호와 이유가 나옵니다. 고장과 이상 징후는 장애 알림으로도 보냅니다.

디스크 상태는 세 곳에서 읽습니다. 여러 곳이 같은 디스크를 알면 하나로 합칩니다. 어느 곳에도 쓰거나 바꾸지 않습니다.

| 어디서 | 보이는 것 | 할 일 |
| --- | --- | --- |
| 서버 | 서버 안의 디스크와 서버에 연결한 디스크 상자(PowerVault ME484 같은 JBOD). ZFS, Linux RAID, MegaRAID와 HPE의 RAID 프로그램, SMART | D-aquila가 설치된 서버는 저절로 됩니다. 다른 서버는 [exporter를 설치](#노드에-exporter-설치)하면 함께 들어갑니다. |
| 서버의 관리 보드 | iDRAC, iLO, XCC 같은 관리 보드가 아는 디스크. RAID 컨트롤러 뒤의 디스크도 보입니다. | [관리 보드에서 전력 읽기](#관리-보드에서-전력-읽기)의 파일에 적은 계정을 그대로 씁니다. 그 계정에 웹 로그인(Redfish) 권한이 있어야 합니다. |
| 저장소 장비 | 컨트롤러가 따로 있는 Dell PowerVault ME4, ME5와 HPE MSA | `관리/설정`의 `연결`에서 `저장소 장비 더하기`를 누르고 관리 주소와 계정을 적습니다. 보기만 할 수 있는 계정이면 충분합니다. |

| 색 | 뜻 |
| --- | --- |
| 초록 | 정상 |
| 빨강 | 고장, 또는 있어야 할 디스크가 보이지 않음 |
| 노랑 | 곧 고장 날 수 있음 (오류가 쌓이거나 수명이 거의 다함) |
| 밝은 파랑 | 새 디스크로 복구 중 |
| 어두운 파랑 | 예비 디스크 |
| 회색 | 알 수 없음 |

- 전에 exporter를 설치한 서버는 디스크를 읽지 않습니다. `setup-exporters.sh deploy`를 한 번 더 실행하세요. Slurm에 없는 서버(저장소 서버 등)는 이름을 적습니다: `sudo bash scripts/setup-exporters.sh deploy mds01 oss01 oss02`
- RAID 컨트롤러가 디스크를 볼륨으로 묶으면 Linux에는 볼륨만 보이고, 그 뒤의 디스크는 보이지 않습니다. 그 서버에 컨트롤러의 프로그램을 설치하거나 관리 보드의 계정을 적어야 고장을 알 수 있습니다. ([RAID 컨트롤러 뒤의 디스크](#raid-컨트롤러-뒤의-디스크))
- 서버에서는 1분에 한 번 `d-aquila-disks.timer`가 작은 프로그램([scripts/disk-states.py](scripts/disk-states.py))을 실행합니다. 디스크를 읽기만 하고, 결과를 `/var/lib/d-aquila`에 적습니다. Python 3이 있어야 합니다. 이 프로그램이 필요 없으면 설치할 때 `D_AQUILA_WATCH_DISKS=false`를 붙이세요. 같은 타이머가 실행하는 [서비스와 폴더](#서버의-서비스와-폴더)의 확인도 함께 꺼집니다. 이미 설치했어도 이렇게 다시 실행하면 타이머가 멈춥니다. 노드의 타이머까지 멈추려면 끝에 `deploy`를 붙여 실행합니다. 이 선택은 업데이트해도 유지되고, 다시 켜려면 `D_AQUILA_WATCH_DISKS=true`로 실행합니다.
- 디스크의 수명과 오류까지 보려면 서버에 `smartmontools`가, NVMe는 `nvme-cli`가 있어야 합니다. 없으면 그 부분만 빠집니다.
- SSD가 정해진 수명을 얼마나 썼는지는 리포트와 Excel 파일에 많이 쓴 것부터 나옵니다. 90%부터는 수명이 거의 다했다고 급하지 않은 알림을 보내고, 그 디스크에 다른 이상이 생기면 따로 알립니다. RAID 컨트롤러 뒤의 SSD는 관리 보드가 알려 줄 때만 나오고, 모르는 SSD는 몇 개인지 적습니다.
- 저장소 장비의 계정은 화면 대신 `/etc/d-aquila/storage.conf`에 적어도 됩니다. 적는 방법은 관리 보드의 파일과 같고, 컨트롤러가 둘이면 주소를 쉼표로 잇습니다.
- 디스크 여러 개가 한꺼번에 사라지면 그 슬롯들은 회색이 되고, 디스크마다가 아니라 상자마다 한 번 알립니다. 대개 케이블, 모듈, 전원의 문제입니다.
- RAID(Linux RAID, MegaRAID, HPE)나 ZFS가 D-aquila를 설치하기 전부터 디스크 없이 돌고 있었으면, 어느 슬롯인지 몰라도 그 디스크 그룹의 이름으로 알립니다. exporter를 전에 설치한 서버는 `setup-exporters.sh deploy`를 한 번 더 실행해야 알 수 있습니다.
- RAID나 ZFS의 데이터가 나빠진 것도 알립니다. ZFS가 고치지 못한 데이터는 급한 장애로, 정기 검사에서 고친 데이터와 RAID 4/5/6에서 맞지 않는 데이터는 7일 동안 이상 징후로 나옵니다. D-aquila는 검사의 결과만 읽고, 검사를 시작하지는 않습니다. 검사는 서버에 켜 두세요: ZFS는 `zpool scrub`, Linux RAID는 Rocky의 `raid-check.timer`나 Ubuntu의 `mdcheck_start.timer`입니다. 60일 넘게 검사하지 않은 디스크 그룹은 리포트와 점검 결과에만 나옵니다. 몇 초 만에 검사가 끝나는 작은 Linux RAID는 언제 검사했는지 알 수 없어서 `모름`으로 나올 수 있습니다.
- 상자를 거치지 않고 서버 기판에 바로 꽂은 디스크(NVMe 등)는 Linux가 슬롯 번호를 모릅니다. 그런 디스크는 번호 대신 장치 이름(`nvme0n1`)으로 부르니, 뺄 때는 일련번호로 찾으세요. 관리 보드의 계정을 적으면 슬롯 번호까지 나옵니다.
- 보이지 않는 디스크는 그 슬롯에 다른 디스크를 꽂을 때까지 고장으로 남습니다. 일부러 뺐다면 랙 그림에서 그 디스크를 누르고 `이 슬롯은 비워 두기`를 누르세요. RAID나 ZFS가 아직 찾고 있는 디스크에는 이 버튼이 나오지 않습니다.
- 디스크가 많은 상자는 모델에 맞는 모양으로 그립니다. 모르는 모델은 슬롯 수에 맞춰 그리므로, 슬롯의 위치가 실제와 다를 수 있습니다. 디스크를 뺄 때는 장비의 표시등과 일련번호를 꼭 함께 확인하세요.

저장소 장비와 관리 보드에서 읽는 부분은 제조사의 설명서와 예제 응답으로 만들고 시험했습니다. 실제 장비에서 다르게 나오면 알려 주세요.

서버에서 이 프로그램과, 서비스와 폴더를 읽는 프로그램을 지우려면 그 서버에서 다음을 실행합니다.

```bash
sudo systemctl disable --now d-aquila-disks.timer
sudo rm -rf /etc/systemd/system/d-aquila-disks.* /etc/systemd/system/d-aquila-states.service /etc/systemd/system/d-aquila-look.service /opt/d-aquila-exporters/disk-states.py /opt/d-aquila-exporters/server-states.py /var/lib/d-aquila
```

### RAID 컨트롤러 뒤의 디스크

다음 둘 가운데 하나가 있으면 볼 수 있습니다. 둘 다 있어도 됩니다.

1. 그 서버에 RAID 컨트롤러의 프로그램을 설치합니다. 비밀번호가 필요 없고, 1~2분 뒤에 저절로 나옵니다.
2. 그 서버의 관리 보드 계정을 [파일에 적습니다](#관리-보드에서-전력-읽기). 팬, 전원, 메모리 같은 부품까지 함께 나옵니다.

| RAID 컨트롤러 | 그 서버에 설치할 프로그램 |
| --- | --- |
| Dell PERC | `perccli`. H965i처럼 최근에 나온 것은 `perccli2` |
| Broadcom MegaRAID와 이 칩을 쓰는 다른 회사의 것 | `storcli`. 96xx처럼 최근에 나온 것은 `storcli2` |
| HPE Smart Array, HPE SR | `ssacli` |
| 부팅용 카드(Dell BOSS, HPE NS204i 등)와 그 밖의 것 | D-aquila가 읽을 수 있는 프로그램이 없습니다. 2번처럼 관리 보드의 계정을 적으세요. |

프로그램은 제조사의 다운로드 페이지에 있습니다. D-aquila가 대신 설치하지는 않습니다.

> HPE NS204i 부팅 카드가 있는 서버는 관리 보드의 계정을 적기 전에 카드의 펌웨어가 1.0.14.1055 이상인지 확인하세요. 그보다 낮으면 디스크를 복구하는 동안 관리 보드로 읽기만 해도 데이터가 어긋날 수 있다고 HPE가 알렸습니다(고객 공지 a00117194en_us). iLO의 화면이나 다른 관제 프로그램도 마찬가지입니다.

둘 다 없으면 디스크가 고장 나도 알림이 가지 않습니다. 그런 서버는 `디스크를 볼 수 없는 서버`로 표시됩니다. `관리/설정`의 `연결`과 하드웨어 화면의 `부품 상태`에는 할 일이 함께 나오고, 첫 화면, 랙, 점검 결과, 리포트에도 나옵니다. 전에 exporter를 설치한 서버는 `setup-exporters.sh deploy`를 한 번 더 실행해야 이 표시가 나옵니다. 다시 실행할 서버의 이름과 명령은 `관리/설정`의 `연결`에 나옵니다. 그 서버에서 직접 볼 수도 있습니다.

```bash
sudo python3 /opt/d-aquila-exporters/disk-states.py --show
```

## 서버 한 대의 모든 것

목록, 랙, 라이브 서버 화면, 찾기, 로그에서 서버를 고르면 그 서버의 화면이 열립니다. 로그를 볼 수 있는 사람(관리자, 운영자, 보기 전용)에게 열리고, 다른 사용자는 전처럼 `노드` 화면의 카드를 봅니다.

- 맨 위에 지금 어떤지 한 문장으로 나오고, 그 서버의 장애가 바로 아래에 옵니다.
- 모델, 일련번호, 보증, 운영체제와 커널, 메모리, 랙의 자리와 지금 값이 나옵니다. 알 수 없는 것은 나오지 않습니다.
- 그래프는 1시간, 24시간, 7일, 30일을 고를 수 있습니다. 문제가 있던 때는 색으로 칠해져 있습니다.
- `이 서버에 있었던 일`에는 장애, 다시 켜진 때, 바뀐 버전, 교체한 부품과 디스크가 최근 것부터 나옵니다. 3년 동안 보관합니다.
- `메모`에는 맡은 사람이나 알아 둘 것을 적습니다. 관리자와 운영자가 적을 수 있고, 첫 줄은 그 서버의 장애 알림에 함께 나갑니다. 받는 곳에 보여도 되는 것만 적으세요.
- `인쇄 · PDF`를 누르면 `서버 이력서`가 됩니다.

부품 교체는 관리 보드가 알려 주는 일련번호로 압니다. 전에 있던 번호가 없어지고 새 번호가 한 시간 넘게 이어져야 교체로 적습니다. 그래픽 카드는 관리 보드가 목록을 늦게 고쳐서 하루까지 걸릴 수 있습니다. 관리 보드가 일련번호를 알려 주지 않는 부품은 적지 못합니다. 교체한 부품은 [리포트](#리포트)의 `바뀐 것`에도 나옵니다.

## 서버의 서비스와 폴더

서버가 켜져 있어도 로그인 서비스가 멈췄거나, 홈 폴더가 빠졌거나, 밤새 저절로 다시 켜졌을 수 있습니다. 서버마다 작은 프로그램([scripts/server-states.py](scripts/server-states.py))이 1분에 한 번 살펴봅니다. 읽기만 하고 아무것도 바꾸지 않습니다. Python 3과 systemd가 있는 Linux 서버에서만 됩니다.

| 보는 것 | 알리는 때 |
| --- | --- |
| 서비스 | 돌고 있던 서비스가 오류로 멈추거나, 켤 때마다 켜지도록 되어 있는데 꺼졌을 때. 로그인, Slurm, 계정 확인, 파일 공유에 쓰는 잘 알려진 서비스만 급한 장애입니다. |
| 폴더 | `/etc/fstab`에 적혀 있고 전에 연결되어 있던 디스크나 저장소가 빠졌을 때 |
| 메모리 | 서버의 메모리가 바닥나 Linux가 프로그램을 강제로 끝냈을 때. Slurm 작업이나 컨테이너가 정한 메모리를 넘겨 끝난 것은 알리지 않습니다. |
| 다시 켜짐 | 정상으로 끈 기록 없이 다시 켜졌을 때. 사람이 끄거나 다시 켠 것, 점검 예약, [점검 일정](#점검-일정), 알림을 멈춘 동안의 것은 알리지 않습니다. 이유는 로그에 있을 때만 적습니다. |
| GPU 드라이버 | NVIDIA 드라이버가 업데이트되었는데 서버를 다시 켜지 않았을 때. 새 GPU 작업이 실패할 수 있어서, D-aquila가 처음 살펴볼 때 이미 그랬어도 알립니다. |

- D-aquila가 처음 살펴볼 때 이미 멈춰 있던 서비스와 빠져 있던 폴더는 알리지 않고, [그 서버의 화면](#서버-한-대의-모든-것)과 랙 그림에서 보입니다.
- 새 커널이 설치되어 다시 켜면 바뀔 수 있는 서버는 `관리/설정`의 `점검 결과`와 `버전 비교`에서 보이기만 하고 알리지 않습니다. 디스크 없이 부팅하는 노드는 보지 않습니다.
- 서버 3대 이상에 같은 일이 생기면 한 번에 묶어서 알립니다. 30분이 넘게 지나 다른 서버에도 생기면 새로 알립니다.
- 일부러 끈 서비스나 더 쓰지 않는 폴더는 `장애` 화면이나 개요의 `알림`에서 `지켜보지 않기`를 누르세요. 그 서버에서만, 또는 모든 서버에서 뺄 수 있고, `관리/설정`의 `장애 알림`에 있는 목록에서 되돌립니다.
- D-aquila가 설치된 서버는 업데이트하면 바로 됩니다. 다른 서버에는 `setup-exporters.sh deploy`를 한 번 더 실행하세요. 서버의 이름이 들어간 명령이 `관리/설정`의 `연결`에 나옵니다. 디스크 없이 부팅하는 노드는 [이미지](#디스크리스-클러스터)를 새로 만드세요.
- 서버를 켠 지 5분이 지나야 살펴봅니다. 그 서버에서 직접 볼 수도 있습니다: `sudo python3 /opt/d-aquila-exporters/server-states.py --show`

## 서버 부품과 하드웨어 기록

서버의 관리 보드(iDRAC, iLO, XCC, Supermicro, OpenBMC)가 아는 것을 5분마다 읽습니다. 장비마다 관리 화면에 따로 로그인하지 않아도 됩니다. 읽기만 하고, 전원이나 설정은 바꾸지 않습니다.

| 읽는 것 | 내용 |
| --- | --- |
| 서버 | 제조사, 모델, 서비스 태그, BIOS와 관리 보드의 버전, 전원, 마지막 부팅 |
| 부품 | 팬, 전원 장치, 온도, CPU, 메모리, GPU와 카드, 네트워크 포트, 배터리, 전압, 덮개의 상태와 값 |
| 펌웨어 | 설치된 버전의 목록 |
| 하드웨어 기록 | 관리 보드가 남긴 문장(Dell은 SEL과 Lifecycle 로그, HPE는 IML). 로그인이나 설정 변경은 빼고 하드웨어에 관한 것만 |

- [관리 보드에서 전력 읽기](#관리-보드에서-전력-읽기)의 파일에 적은 계정을 그대로 씁니다. 그 계정에 웹 로그인(Redfish) 권한이 있어야 합니다. 거절당하면 15분에 한 번만 다시 묻습니다.
- 계정이 없거나 관리 보드가 답하지 않으면 IPMI exporter가 Prometheus로 보내는 센서 값으로 대신합니다. 이때는 팬, 온도, 전압처럼 센서가 있는 것만 나옵니다.
- 부품이 고장 나거나 이상하면 [장애 알림](#장애-알림)을 보냅니다. 처음부터 꽂지 않은 두 번째 전원처럼 일부러 그렇게 둔 것은 알리지 않습니다. 한 번이라도 정상이던 것이 달라지면 알립니다.
- 하드웨어 기록은 400일, 5,000개까지 `/opt/d-aquila/generated/parts-log.json`에 남깁니다. 관리 보드에서 기록을 지워도 여기에는 남습니다. 부품의 마지막 상태는 같은 폴더의 `parts.json`에 있습니다.
- 관리 보드의 시계가 틀리거나 시간대를 알려 주지 않으면 그 기록에 표시합니다.
- 관리 보드가 한 번 바쁘거나 답을 절반만 주면 조금 전의 값을 그대로 보여 주고 다시 묻습니다. 로그인은 관리 보드마다 하나만 쓰고, D-aquila를 끌 때 로그아웃합니다.

### 부품을 보는 화면

`하드웨어` 화면의 위쪽에서 고릅니다. 첫 번째는 [3D 랙](#3d-랙)이고, 나머지 셋은 운영자와 관리자만 봅니다. Windows Edition에는 없습니다.

| 탭 | 보이는 것 |
| --- | --- |
| 부품 상태 | 모든 서버를 한 표에 보여 줍니다. 칸마다 초록 체크(정상), 노란 세모(확인 필요), 빨간 X(고장), 회색 줄(알 수 없음)과 부품의 수가 있고, 고장 난 서버가 맨 위에 옵니다. |
| 하드웨어 기록 | 모든 서버의 기록을 최근 것부터 보여 줍니다. 처음에는 문제만 나오고, 서버, 부품, 기간, 낱말로 고를 수 있습니다. 줄을 누르면 코드와 제조사가 알려 준 할 일이 나옵니다. |
| 부품과 펌웨어 | 모델마다 어느 서버의 BIOS와 펌웨어 버전이 다른지 보여 줍니다. 서비스 태그나 부품, 디스크의 일련번호로 찾을 수 있습니다. |

- `부품 상태`에서 서버를 누르면 그 서버만 자세히 나옵니다. 부품마다 지금 값과 제조사가 정한 기준, 최근 기록, 펌웨어 버전이 있습니다.
- 서버를 켜고 끄거나 원격 화면을 보는 일은 관리 보드의 페이지에서 합니다. 관리자에게는 그 페이지를 여는 버튼이 보입니다. 브라우저를 쓰는 PC가 관리 네트워크에 연결되어 있어야 열립니다.
- 두 번째 전원처럼 처음부터 달랐던 것은 파란 표시(참고)로만 보여 줍니다.
- 고장 난 부품은 개요 화면의 상태와 알림에도 나옵니다.

제조사의 설명서와 공개된 예제 응답으로 만들고 시험했습니다. 실제 장비에서 다르게 나오면 알려 주세요.

## 스위치와 전원 장치

스위치, UPS, 랙 전원 장치(PDU), 전원 전환 장치(ATS)를 지켜봅니다. 정전이 나거나 팬, 전원 장치, 포트가 고장 나면 [장애 알림](#장애-알림)을 보내고, 하드웨어 화면의 `스위치·전원`과 랙 그림, [리포트](#리포트)에도 나옵니다. 더하지 않으면 어느 화면에도 나오지 않습니다.

### 장비 더하기

1. 장비의 관리 화면에서 SNMP를 켜고, D-aquila가 설치된 서버의 접속을 **읽기 전용**으로 허용합니다.
2. `관리/설정`의 `연결`에서 `스위치·전원 장비 더하기`를 누르고 관리 주소와 커뮤니티 이름을 적습니다. SNMPv3를 쓰면 사용자 이름과 비밀번호를 적습니다.
3. 저장하면 바로 물어보고, 무슨 장비인지 알려 줍니다. 연결되지 않으면 이유와 할 일이 나옵니다.

여러 대는 `192.0.2.10-192.0.2.40`이나 `192.0.2.0/24`처럼 주소의 범위를 적으면 찾아서 목록으로 보여 줍니다. 그 가운데 더할 것을 고릅니다. 한 번에 1,024개 주소까지 찾습니다.

D-aquila는 읽기만 합니다. 장비를 끄거나 설정을 바꾸는 기능은 프로그램 안에 없습니다. SNMPv3를 쓸 수 있는 장비라면 그쪽이 안전합니다. 커뮤니티 이름은 암호화되지 않고 네트워크를 지나갑니다.

### 지켜보는 것

| 장비 | 보이는 것 | 알리는 때 |
| --- | --- | --- |
| 스위치 | 포트마다 연결과 속도, 오가는 양, 오류, 연결된 장비. 팬, 전원 장치, 온도 | 늘 쓰던 포트가 끊기거나 느려질 때, 자꾸 끊겼다가 붙을 때, 전송 오류가 늘 때. 팬이나 전원 장치가 고장 났을 때 |
| UPS | 들어오는 전원, 배터리 충전량과 남은 시간, 부하, 배터리 온도, 마지막 정전 | 정전으로 배터리를 쓸 때, 배터리가 곧 바닥날 때, 배터리를 교체할 때가 됐을 때, 과부하, 바이패스, 자가 진단 실패 |
| 랙 전원 장치 | 전체와 뱅크마다 전류와 한계, 전력, 콘센트, 온도와 습도 | 한계의 80%에 가까워지거나 넘을 때, 차단기가 내려갔을 때 |
| 전원 전환 장치 | 두 전원의 상태와 지금 쓰는 쪽 | 한쪽 전원이 끊겼을 때, 전환 장치가 고장 났을 때 |

- 1분마다, UPS는 30초마다 묻습니다. 정전은 1분 넘게 이어지면 알리고, 남은 시간과 배터리가 몇 %인지 함께 적습니다. 배터리가 거의 남지 않으면 한 번 더 알립니다.
- 포트는 늘 연결되어 있던 것만 알립니다. 가끔 쓰는 포트나 처음부터 비어 있던 포트는 알리지 않습니다.
- 일부러 뺀 케이블이나 부품은 `스위치·전원`에서 그 장비를 열고 `일부러 뺐음`을 누르면 알림이 바로 끝납니다. 그대로 두면 포트는 7일 뒤에 지금 상태를 정상으로 봅니다.
- 서버의 케이블이 빠지면 서버가 스스로 알리므로, 같은 케이블을 스위치가 또 알리지 않습니다.
- 어느 포트에 어느 서버가 꽂혀 있는지는 스위치가 기억하는 주소(MAC)와 LLDP로 압니다. 따로 적을 것이 없습니다.
- 비밀번호나 커뮤니티 이름을 장비에서 바꾸면 `상태를 볼 수 없음`이라고 알립니다. `관리/설정`의 `연결`에서 다시 적으세요.
- UPS와 스위치, 전원 전환 장치는 랙에도 그려지고, 다른 장비처럼 끌어서 옮길 수 있습니다. 랙 뒤에 세워 두는 랙 전원 장치는 그리지 않습니다.

### 어느 제조사의 장비를 볼 수 있나

장비 대부분이 따르는 표준(포트, 부품, UPS)은 제조사와 관계없이 읽습니다. 표준에 없는 것은 제조사마다 따로 읽습니다.

| 장비 | 표준보다 자세히 보는 제조사 |
| --- | --- |
| 스위치 | Cisco, Dell, Edgecore, Extreme, FS, HPE와 HPE Aruba, Huawei, Juniper, NETGEAR, Ruijie, Supermicro, Ubiquiti. Arista와 NVIDIA(Mellanox)는 표준으로 모두 보입니다. |
| UPS | APC, CyberPower, Dell, Delta, Eaton, HPE, Socomec, Vertiv |
| 랙 전원 장치 | APC, ATEN, CyberPower, Dell, Eaton, Enlogic, HPE, Panduit, Raritan, Rittal, Server Technology, Vertiv |
| 전원 전환 장치 | APC, CyberPower, Eaton, Riello |

표에 없는 장비도 더할 수 있습니다. 읽을 수 있는 것이 하나도 없으면 응답하는지만 지켜보고, 화면에 그렇게 적습니다.

제조사의 설명서와 공개된 실제 장비 70여 대의 응답 기록으로 만들고 시험했습니다. 실제 장비에서 다르게 나오면 알려 주세요.

## 서비스 감시

`관리/설정`의 `서비스 감시`에서 웹 화면, 로그인 서버, 파일 서버처럼 늘 답해야 하는 것과, 백업처럼 때마다 끝나야 하는 작업을 지켜봅니다. 문제가 생기면 [장애 알림](#장애-알림)을 보내고, 개요 화면과 [리포트](#리포트)에도 나옵니다. 하나도 더하지 않으면 다른 화면에는 나오지 않습니다. 더하고 빼는 일은 관리자만 할 수 있고, 주소도 관리자에게만 보입니다.

### 서비스

이름과 웹 주소를 적습니다. 웹이 아니면 `ldap.example.com:636`처럼 서버와 포트를 적습니다. `지금 확인하기`를 누르면 지금 어떻게 보이는지 바로 알 수 있습니다. 이 서버가 쓰는 LDAP과 NFS 서버, D-aquila와 Open OnDemand의 주소는 아래에 나오고, `지켜보기`를 누른 것만 더해집니다.

- **D-aquila가 설치된 서버에서** 1분마다 확인합니다. 이 서버에서 접속할 수 없는 주소는 사용자에게 잘 보여도 문제로 나옵니다.
- 답이 없거나, 화면 대신 오류가 오거나(400번대와 500번대), 꼭 있어야 한다고 적은 글이 화면에 없으면 문제로 봅니다. 로그인을 요구하는 답(401, 403)은 정상입니다. 5초 뒤에 한 번 더 확인하고, 정한 시간(처음에는 3분) 동안 그대로면 알립니다.
- 암호화된 접속이면 인증서의 기간도 봅니다. 끝나기 30일, 14일, 7일, 1일 전과 끝났을 때 알리고, 7일 전부터는 급한 장애로 다룹니다. 포트에서 인증서를 보지 못하면 처음에는 5분 뒤에, 나중에는 하루에 한 번 다시 확인합니다.
- 다른 서버의 서비스가 함께 멈춰서 하나에도 닿지 않으면 이 서버의 네트워크 문제로 보고 한 번만 알립니다. 한 서버에 있는 서비스들만 멈췄거나, 오래 멈춰 있던 서비스에 이어 다른 하나가 멈춘 것이면 서비스마다 알립니다.
- 답의 내용은 저장하지도 보여 주지도 않습니다. 답한 시간과 속도만 1년 남깁니다.
- 접속은 http, https, TCP만 합니다. 시간 서버(NTP)와 DNS는 UDP로 답해서 볼 수 없습니다.

### 정기 작업

작업마다 긴 열쇠가 든 주소를 하나 만듭니다. 작업이 끝날 때 이 주소를 부르면 D-aquila가 끝난 것을 알고, 정한 시간까지 오지 않거나 실패를 알리면 장애 알림을 보냅니다. 화면에 나오는 한 줄을 작업 명령 바로 뒤에 붙입니다.

```bash
/usr/local/bin/backup.sh; curl -fsS -m 10 --retry 3 -o /dev/null "http://aquila.example.com:8000/api/beat/긴열쇠/$?"
```

- 주소 끝의 `$?`는 앞 명령의 종료 코드입니다. 0이 아니면 실패로 봅니다.
- 주소는 만들 때 한 번만 보입니다. 잃어버렸거나 남에게 보였으면 `새 주소 만들기`를 누르세요. 이전 주소는 바로 쓸 수 없게 됩니다.
- 첫 신호가 온 뒤부터 지켜봅니다.
- HTTPS를 켠 설치도 이 신호는 8000 포트에서 암호화 없이 받습니다. 이 주소를 안다고 해도 작업이 끝났다고 알리는 일만 할 수 있습니다. 작업이 도는 서버에서 8000 포트로 접속할 수 있어야 합니다.
- D-aquila가 꺼져 있던 동안의 신호는 알 수 없으므로, 그때 왔어야 할 신호는 늦었다고 알리지 않습니다. 그 전에 이미 늦은 작업은 신호가 올 때까지 늦은 것으로 남습니다.
- 간격이나 늦어도 되는 시간을 바꾸면 바꾼 때부터 다시 셉니다.

## 웹에서 Slurm 작업 하기

[전체 설치](#관제-전용과-전체-설치)에서만 쓸 수 있습니다. 일반 사용자는 Linux 계정으로 로그인하면 바로 작업 화면을 봅니다. 터미널에서 하던 일을 여기서 할 수 있습니다.

| 터미널 | D-aquila |
| --- | --- |
| `sbatch train.sh` | 작업 제출. 스크립트를 직접 쓰거나, 내 PC 또는 서버에서 엽니다. `#SBATCH` 값은 입력란으로 옮겨집니다. |
| `squeue --me`, `squeue` | 내 작업, 전체 큐. 대기 중이면 이유를 함께 보여 줍니다. |
| `scontrol show job` | 작업 이름을 누르면 자원, 노드, 시간, 작업 폴더가 나옵니다. |
| `tail -f slurm-123.out` | 작업 상세의 출력, 에러 탭. 실행 중에는 자동으로 이어집니다. |
| `scancel`, `scontrol hold/release/requeue` | 작업 상세의 취소, 보류, 보류 해제, 처음부터 다시 실행 |
| `scp`, `ls`, `vi`, `mv`, `rm` | 파일 화면. 파일과 폴더를 올리고, 파일을 받고, 텍스트 파일을 고치고, 이름을 바꾸거나 지웁니다. |
| `srun --pty bash`, `jupyter lab` | Jupyter 열기. 계산 노드의 JupyterLab을 새 탭에서 엽니다. 그 안에 터미널이 있습니다. |
| `sacct` | 지난 작업. 끝난 작업의 출력과 스크립트를 다시 보고, 같은 설정으로 새로 제출합니다. |

작업 배열, 선행 작업, 여러 노드, Slurm 계정, QOS는 제출 화면의 고급 설정에 있습니다. 입력란에 없는 옵션은 스크립트에 `#SBATCH`로 적으면 그대로 적용됩니다. 스크립트에 남은 값이 입력란과 다르면 제출하기 전에 알려 줍니다.

### 누구의 권한으로 실행되나

제출과 제어는 로그인한 사용자의 Linux 계정으로 실행합니다. 출력 파일과 폴더도 그 계정의 권한으로 읽습니다. 그래서 Slurm의 계정·QOS 한도와 파일 권한이 터미널에서와 똑같이 적용됩니다.

- 본인 작업만 취소하거나 보류할 수 있습니다. 다른 사용자의 작업은 관리자와 운영자만 다룰 수 있고 [변경 기록](#변경-기록)에 남습니다.
- 승인 워크플로우로 제출된 작업은 승인한 사람이 아니라 요청한 사람의 작업이 됩니다.
- 이 기능에는 D-aquila가 root로 실행되어야 합니다. 기본 Docker 설정이 그렇습니다.
- LDAP, AD 계정도 서버에 연결돼 있으면 로컬 계정과 똑같이 쓸 수 있습니다. [로그인 방식](#로그인-방식)을 참고하세요.
- `D_AQUILA_AUTH_MODE=disabled`이면서 root로 실행 중이면 제출을 막습니다.

### 파일

- 파일 화면에서 파일이나 폴더를 올립니다. 끌어다 놓아도 됩니다. 이미 있는 파일은 물어본 뒤에만 덮어씁니다.
- 스크립트 파일은 고친 뒤 바로 작업으로 제출할 수 있고, 작업 상세에서 작업 폴더를 바로 열 수 있습니다.
- root로 로그인하면 파일 메뉴와 Jupyter는 나오지 않습니다. 서버 전체의 파일이 열리게 되기 때문입니다. 자기 계정으로 로그인하세요.
- 텍스트 편집은 1MB 이하의 UTF-8 파일만 됩니다. 연 뒤에 다른 곳에서 바뀐 파일은 확인 없이 덮어쓰지 않습니다.
- 지우기는 되돌릴 수 없습니다. 홈 폴더와 그 상위 폴더는 지우거나 옮길 수 없습니다. 지우기와 옮기기는 [변경 기록](#변경-기록)에 남습니다.
- 올리기, 받기, 고치기, 지우기에는 `파일 올리고 고치기` 권한이 필요하고, [작업 규칙](#작업-규칙)에서 작업 제출이 켜져 있어야 합니다. 없으면 보기만 됩니다.
- 파일 하나의 최대 크기는 10GB이며 `D_AQUILA_MAX_UPLOAD_GB`로 바꿉니다. 끊기면 처음부터 다시 올려야 하므로, 아주 큰 데이터는 `scp`나 `rsync`가 낫습니다.

컨테이너는 서버의 파일 시스템을 읽기 전용으로 연결하고 `/home`만 쓰기 가능하게 연결합니다. `/dev/shm`이나 `/run/user`처럼 `/dev`, `/run`, `/proc`, `/sys` 아래에 있는 파일은 파일 화면에 나오지 않습니다. 홈 폴더가 다른 곳에 있으면 설치할 때 `D_AQUILA_HOME_DIR=/경로`를 지정하세요. 다른 저장소에도 쓰게 하려면 설치 폴더에 `docker-compose.override.yml`을 만들고 다시 시작합니다.

```yaml
services:
  d-aquila:
    volumes:
      - /data:/host/data:rslave
```

`:rslave`는 `/data` 아래에 나중에 연결되는 폴더도 보이게 합니다. autofs가 연결하는 저장소는 이렇게 적어 두어야 항상 쓸 수 있습니다. 적지 않으면 컨테이너가 뜰 때 이미 연결돼 있었는지에 따라 읽기만 될 수 있습니다.

### Jupyter

작업 화면의 `Jupyter 열기`에서 자원과 시간을 정하면 Slurm 작업으로 JupyterLab이 실행됩니다. 준비되면 `JupyterLab 열기` 버튼이 나옵니다. 제한 시간이 지나거나 작업을 취소하면 꺼집니다.

- JupyterLab은 로그인한 사용자의 계정으로 실행되고 본인만 열 수 있습니다. [작업 규칙](#작업-규칙)의 한도도 똑같이 적용됩니다. 직접 쓴 스크립트를 막은 클러스터에서는 일반 사용자가 Jupyter를 열 수 없습니다.
- 계산 노드에 설치된 JupyterLab을 먼저 찾습니다. 없으면 사용자의 홈 폴더(`~/.d-aquila/jupyter-env`, 약 240MB)에 설치합니다. 이때 계산 노드가 인터넷에 연결되어 있어야 합니다. 원하지 않으면 선택을 끄세요.
- 쓰던 conda 환경이나 모듈은 `준비 명령`에 적습니다. 모든 사용자에게 필요한 명령은 관리자가 설치할 때 `D_AQUILA_JUPYTER_SETUP`으로 정합니다.
- 계산 노드에 `openssl`과 `bash`가 있어야 합니다. 직접 설치하게 하려면 `python3`와 가상 환경 기능(Ubuntu는 `python3-venv`)도 필요합니다.
- 계산 노드에 방화벽이 있으면 D-aquila가 설치된 서버에서 오는 20000-29999 포트를 열어야 합니다. 범위는 `D_AQUILA_JUPYTER_PORTS`로 바꿉니다. D-aquila와 계산 노드 사이는 작업마다 새로 만든 인증서로 암호화합니다.

```bash
sudo D_AQUILA_JUPYTER_SETUP="module load python" D_AQUILA_JUPYTER_PORTS=21000-21999 bash scripts/install.sh
```

Jupyter를 끄려면 `D_AQUILA_ENABLE_JUPYTER=false`로 설치합니다.

### 켜는 방법

작업 제출은 전체 설치에서도 기본으로 꺼져 있습니다. 관리자가 `관리/설정`의 `작업 제출`에서 `여기에서 작업 제출하기`를 켜거나, 설치할 때 켭니다.

```bash
sudo D_AQUILA_MODE=full D_AQUILA_ENABLE_SUBMIT=true bash scripts/install.sh
```

사용자 비밀번호가 네트워크를 지나가므로, 사용자에게 열기 전에 [접속 암호화](#접속-암호화)가 켜져 있는지 확인하세요. 이미 쓰는 웹 서버가 있다면 대신 그 서버를 HTTPS 리버스 프록시로 앞에 두고 `sudo D_AQUILA_COOKIE_SECURE=true bash scripts/install.sh`로 설치하세요. D-aquila 자체의 암호화는 꺼지고, 프록시를 거쳐 HTTPS로 접속할 때만 로그인이 유지됩니다. 프록시가 같은 서버에 있으면 `D_AQUILA_BIND=127.0.0.1`도 함께 붙여, 프록시를 거치지 않고는 열 수 없게 하세요.

nginx를 앞에 둔다면 다음처럼 설정합니다. 이 설정이 없으면 1MB가 넘는 파일을 올릴 수 없고, Jupyter의 노트북과 터미널이 연결되지 않으며, 로그인 실패를 모두 같은 주소로 셉니다.

```nginx
server {
    listen 443 ssl;
    server_name hpc.example.org;
    ssl_certificate     /etc/pki/tls/certs/hpc.crt;    # 중간 인증서까지 든 파일
    ssl_certificate_key /etc/pki/tls/private/hpc.key;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 1d;
        proxy_request_buffering off;
        client_max_body_size 10g;
    }
}
```

`$connection_upgrade`는 `http` 블록에 한 번 정의합니다.

```nginx
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}
```

### 작업 규칙

`관리/설정`의 `작업 제출`에서 정합니다.

- 여기에서 작업 제출하기: 끄면 아무도 D-aquila에서 제출할 수 없습니다.
- 작업을 넣을 수 있는 파티션
- 작업 하나가 쓸 수 있는 최대 CPU, GPU, 메모리, 실행 시간
- 직접 쓴 스크립트 허용: 끄면 일반 사용자는 템플릿으로만 제출할 수 있습니다.
- 승인하면 바로 제출하기: 켜면 승인과 동시에 `sbatch`를 실행합니다. 처음에는 꺼져 있습니다. 실행 시간이 짧은 템플릿으로 먼저 시험해 보세요.

노드와 태스크를 모두 더한 작업 전체의 요청량으로 검사하며, 스크립트의 `#SBATCH`로 요청한 GPU와 CPU도 포함합니다. 이 규칙은 D-aquila에서 제출할 때만 적용됩니다. 터미널까지 막으려면 Slurm QOS를 사용하세요.

### 템플릿과 승인

자주 쓰는 작업을 템플릿으로 만들어 두면, 사용자는 값을 하나하나 적지 않고 템플릿을 골라 제출합니다.

1. 관리자나 운영자가 `관리/설정`의 `작업 제출`에서 템플릿을 만듭니다. `승인을 받아야 실행하기`를 켤 수 있습니다.
2. 사용자가 작업 제출 창에서 템플릿을 고릅니다. 승인이 필요한 템플릿이면 `제출` 대신 `승인 요청`을 누릅니다.
3. 관리자나 운영자가 같은 화면의 `승인 요청`에서 승인하거나 반려합니다. [변경 기록](#변경-기록)에 남습니다.
4. 승인되면 요청한 사용자의 작업 화면에 `제출` 버튼이 나타납니다. `승인하면 바로 제출하기`를 켜 두었으면 승인과 동시에 제출됩니다.

### 알아둘 점

- 출력은 `/host`로 연결한 서버의 파일 시스템에서 읽습니다. 컨테이너가 뜬 뒤에 마운트한 홈 폴더도 보입니다. 보이지 않으면 [autofs로 연결되는 홈 폴더](#autofs로-연결되는-홈-폴더)의 확인 명령을 실행해 보세요.
- `sacct`를 쓸 수 없는 클러스터에서는 D-aquila에서 제출한 작업만 지난 작업에 나옵니다. 이 기록은 `generated/submissions`에 저장됩니다.
- 폴더를 한 번에 받는 기능은 없으므로, 작업에서 `tar`로 묶은 뒤 받으세요.
- 로그인 노드의 터미널은 없습니다. 터미널은 Jupyter 안에서 쓰며, 작업이 실행되는 계산 노드에서 열립니다.

## Slurm 연동

D-aquila는 설치된 서버(로그인 노드 또는 마스터 노드)의 Slurm 명령을 사용합니다. 클러스터와 버전이 같아서 새 Slurm에서도 그대로 동작합니다. 관제 전용에서는 조회 명령(`sinfo`, `squeue`, `sacct`, `scontrol show`, `sacctmgr show event`, `sreport cluster utilization`)만 쓰고, 컨테이너에 든 Slurm client는 쓰지 않습니다.

- `sinfo`, `squeue`, `scontrol`
- `sbatch`, `scancel`
- `sacct`, `sacctmgr`: 작업 기록과 계정 목록. 없어도 나머지는 동작합니다.

서버의 명령은 읽기 전용으로 연결된 `/host`에서 `chroot` 방식으로 실행합니다. `/usr/bin`, `/usr/local/bin`, `/opt/slurm/bin`에서 찾습니다. 서버의 명령이 없거나 컨트롤러와 통신하지 못할 때만 컨테이너에 포함된 Slurm client를 씁니다. 이것은 버전이 오래되어 새 클러스터에서는 `Zero Bytes were transmitted or received` 같은 오류가 날 수 있습니다. 작업이 두 번 제출되지 않도록, 통신이 되는 쪽을 먼저 확인한 뒤 `sbatch`는 한 번만 실행합니다.

서버의 명령을 쓰지 않으려면 다음처럼 설치합니다. 업데이트해도 그대로 유지됩니다. 관제만 하는 설치는 서버의 명령만 쓰므로, 이렇게 하면 Slurm 정보가 나오지 않습니다.

```bash
sudo D_AQUILA_HOST_SLURM_FALLBACK=false bash scripts/install.sh
```

## 전력과 온도

서버 전체가 쓰는 전력은 다음 가운데 되는 방법으로 읽습니다. 서버마다 방법이 달라도 됩니다.

| 어디에서 | 무엇이 나오나 | 할 일 |
| --- | --- | --- |
| 이 서버의 전력계 | D-aquila가 설치된 서버의 전력 | 없습니다. 서버에 전력계가 있고 Linux가 읽을 수 있으면 저절로 나옵니다. |
| 노드의 전력계 | node_exporter가 있는 노드의 전력 | 없습니다. 위와 같습니다. |
| 관리 보드(BMC, iDRAC, iLO) | 파일에 적은 서버의 전력 | [파일을 하나 만듭니다.](#관리-보드에서-전력-읽기) |
| IPMI exporter | 서버의 전력과 흡기 온도 | 이미 쓰고 있을 때만 [Prometheus에 연결합니다.](#ipmi-exporter를-쓰고-있을-때) |

아무 방법도 없으면 이 서버의 CPU가 스스로 잰 전력과, GPU 측정 프로그램이 알려 주는 GPU 전력만 나옵니다.

### 관리 보드에서 전력 읽기

D-aquila가 설치된 서버에 `ipmitool`을 설치하고, 관리 보드의 주소와 계정을 적은 파일을 만듭니다. Ubuntu에서는 `dnf` 대신 `apt`를 씁니다.

```bash
sudo dnf install ipmitool
sudo install -d -m 755 /etc/d-aquila
sudo install -m 600 /dev/null /etc/d-aquila/bmc.conf
sudo vi /etc/d-aquila/bmc.conf
```

```text
# 모든 서버에 같은 계정을 쓰면 한 번만 적습니다. 비밀번호는 줄 끝까지입니다.
user      <계정>
password  <비밀번호>

# 서버 이름과 관리 보드의 주소
gpu01     10.0.9.11
gpu02     10.0.9.12

# 계정이 다른 서버는 그 줄에 이어 적습니다.
login01   10.0.9.5    <계정>    <비밀번호>
```

저장하면 1분 안에 전력/온도 화면에 나옵니다. 다시 시작하지 않습니다. 값이 안 나오는 서버가 있으면 같은 화면의 `알림`에 이유가 나옵니다.

- 서버 이름은 Slurm이나 저장소에서 쓰는 이름과 같게 적으세요.
- 전력만 읽으려면 가장 낮은 권한(User)의 계정이면 됩니다. 디스크와 부품까지 보려면 그 계정에 웹 로그인(Redfish) 권한이 더 필요합니다. 관리자 계정 대신 보기만 하는 계정을 따로 만드는 것이 안전합니다.
- 관리 보드의 설정에서 `IPMI over LAN`이 켜져 있어야 합니다.
- HPE NS204i 부팅 카드가 있는 서버는 계정을 적기 전에 [그 카드의 펌웨어](#raid-컨트롤러-뒤의-디스크)부터 확인하세요.
- 비밀번호가 들어 있으므로 `root`만 읽을 수 있게 두세요(`chmod 600`). 다른 사람도 읽을 수 있으면 D-aquila는 이 파일을 쓰지 않습니다.
- 비밀번호는 화면, 로그, 실행 중인 프로그램의 목록에 나오지 않습니다.
- 관리 보드가 로그인을 거절하면 15분에 한 번만 다시 묻습니다. 틀린 비밀번호로 계정이 잠기는 것을 막습니다. 파일을 고치면 바로 다시 묻습니다.
- 이미 `서버이름 계정 비밀번호`를 한 줄씩 적어 둔 파일이 있으면 `accounts /경로/파일` 한 줄로 그 파일을 읽습니다. 그 파일도 `root`만 읽을 수 있어야 합니다.
- 암호화 방식(cipher suite)은 스스로 찾습니다. 하나로 정하려면 `cipher 17`처럼 적습니다.

### IPMI exporter를 쓰고 있을 때

IPMI exporter가 Prometheus에 연결되어 있으면 전력/온도 화면에 흡기 온도 센서와 전력 센서, 수집 상태가 함께 나옵니다.

센서 이름은 장비와 BMC 구현에 따라 다를 수 있습니다. D-aquila는 `ipmi_sensor_value` metric에서 `inlet`, `intake`, `ambient`, `front`, `power`, `watt`, `pwr` 등의 이름을 기준으로 전력/흡기 센서를 분류합니다.

## 로그와 변경 기록

`로그` 화면은 서버들이 남긴 로그를 읽어 **있었던 일**로 묶고, 무슨 뜻이고 무엇을 하면 되는지 쉬운 말로 보여 줍니다. 로그를 읽을 줄 몰라도 됩니다.

| 보이는 것 | 알 수 있는 것 |
| --- | --- |
| 맨 위의 한 문장 | 기록에서 찾은 확인할 일이 있는지, 있으면 무엇인지 |
| `지금 해결되지 않은 문제` | 기록과 따로 D-aquila가 지금 알고 있는 문제의 수. 누르면 개요의 알림으로 갑니다. |
| `지금 확인할 일`, `지켜볼 일`, `알아 둘 일` | 얼마나 급한지. 누르면 그 일만 보입니다. |
| `언제 있었나요` | 일이 몰린 시간. 막대를 누르거나 끌면 그때 일만 보입니다. |
| 목록 | 언제 어느 서버에서 몇 번 있었는지. 누르면 뜻과 할 일, 로그 원문이 나옵니다. |
| `서버가 남긴 문장 그대로 보기` | 서버들이 방금까지 남긴 문장 200줄 |

- 같은 일은 한 줄로 묶습니다. 한 주소에서 로그인을 37번 틀리면 37줄이 아니라 `37번`이 붙은 한 줄입니다.
- 저절로 끝난 일에는 `해결됨`이 붙습니다. 끊겼던 네트워크가 다시 연결되거나, 멈췄던 서비스가 다시 켜졌을 때입니다.
- 로그인 시도와 관리자 명령, 갑자기 꺼진 서버, 메모리 부족, 디스크와 메모리와 GPU의 오류, 가득 찬 저장 공간, 끊긴 저장소와 네트워크, 멈춘 서비스, 응답이 없거나 새 작업을 받지 못하는 노드, 연결이 끊긴 계정 서버와 Slurm을 알아봅니다. D-aquila가 스스로 찾은 장애도 함께 나옵니다.
- 뜻을 모르는 오류는 숨기지 않고, 프로그램이 남긴 문장을 그대로 보여 줍니다. 서버가 늘 남기는 의미 없는 경고만 빼고, 몇 개를 뺐는지 맨 아래에 적습니다.
- 기간은 1시간, 6시간, 24시간, 7일 가운데 고릅니다. 서버가 그보다 짧게 보관하면 있는 만큼만 나오고, 언제부터의 기록인지 적습니다.
- 다른 서버의 로그를 rsyslog로 이 서버에 모으고 있으면 그 서버들의 일도 서버 이름과 함께 나옵니다. 몇 대의 기록인지 화면에 적습니다. ([다른 서버의 기록도 보기](#다른-서버의-기록도-보기))
- 서버를 고르면 맨 위의 문장과 숫자, 막대가 모두 그 서버의 이야기로 바뀝니다. 다른 서버에 급한 일이 있으면 그것도 적습니다.
- 기록을 다 읽지 못했으면 초록색 표시를 하지 않습니다. 새 기록이 2분 넘게 오지 않으면 `지금 어떤지 알 수 없습니다`라고 하고, 언제까지의 내용인지 적습니다.
- 로그는 읽기만 하고 따로 저장하지 않습니다. 보는 사람이 없으면 읽지도 않습니다. 로그아웃하거나 세션이 끝나면 화면에서도 모두 지웁니다.

읽는 곳은 서버의 systemd journal과 `/var/log`의 `messages`, `syslog`, `secure`, `auth.log`, `kern.log`입니다. Windows Edition은 이벤트 로그의 System, Security, Application을 읽습니다. 읽지 못한 것이 있으면 화면 맨 아래에 이유가 나옵니다.

### 다른 서버의 기록도 보기

메모리 부족, 디스크 오류, GPU 오류는 대개 그 일이 난 서버의 기록에만 남습니다. 각 서버가 rsyslog로 기록을 보내면 이 화면에 함께 나옵니다. 클러스터 안쪽 네트워크에서만 쓰세요. 기록은 암호화되지 않은 채 오갑니다.

1. D-aquila 서버에서 받을 준비를 합니다. `/etc/rsyslog.d/10-receive.conf`에 적고 `sudo systemctl restart rsyslog`를 실행합니다.

   ```text
   module(load="imtcp")
   input(type="imtcp" port="514")
   ```

2. 방화벽이 켜져 있으면 클러스터 안쪽에서 오는 TCP 514번을 여세요. 인터넷에는 열지 마세요.
3. 보낼 서버마다 `/etc/rsyslog.d/90-send.conf`에 적고 `sudo systemctl restart rsyslog`를 실행합니다. 주소는 D-aquila 서버의 것입니다.

   ```text
   *.* action(type="omfwd" target="10.0.0.1" port="514" protocol="tcp" queue.type="LinkedList" queue.size="10000" action.resumeRetryCount="-1")
   ```

기록은 받는 서버의 `/var/log/messages`나 `/var/log/syslog`에 쌓이므로 저장 공간을 확인하세요.

### 변경 기록

로그 화면의 `변경 기록` 탭은 누가 언제 D-aquila에 로그인하고 무엇을 바꿨는지 보여 줍니다. 다음을 적습니다.

- 로그인, 로그인 실패, 로그아웃
- 작업 제출, 취소, 보류, 다시 실행
- 파일 옮기기와 지우기
- 승인 요청, 승인, 반려
- `관리/설정`에서 바꾼 것 모두: 점검, 버전, 보증, 연결, 장애 알림, 사람과 권한, 이름, 여러 클러스터, 작업 규칙, 템플릿
- 지켜볼 서버가 저절로 들어오거나 빠진 것
- 랙 배치와 서버 이름

화면에는 최근 120개가 나오고, 파일에는 모두 남습니다.

```text
/opt/d-aquila/generated/audit.log
```

## 리포트

`리포트` 화면은 지난달에 무슨 일이 있었는지 한 번에 정리합니다. 그대로 인쇄해서 고객에게 드리는 문서입니다. 가동률, 장애, 사용률, 작업, 저장 공간과 디스크, 전력과 온도, 장비와 보증, 바뀐 것, 그리고 할 일을 급한 순서로 적습니다. 같은 길이의 바로 앞 기간과 비교하고, 한 번에 400일까지 볼 수 있습니다. 사용자 이름이 나오므로 로그를 볼 수 있는 사람만 봅니다.

1. 위에서 기간을 고릅니다: 지난달, 이번 달, 지난 7일, 지난 3개월, 올해, 지난해, 직접 고르기. `지난해`는 지난해의 기록이 하루라도 있을 때 나옵니다. 지난 7일과 지난 3개월에는 아직 끝나지 않은 오늘과 이번 달이 들어가지 않습니다. 처음에는 지난달이 열리고, 설치한 지 얼마 되지 않아 지난달 기록이 없으면 이번 달이 열립니다.
2. 관리자는 `담당자 의견`에 몇 줄을 적고 저장합니다. 의견은 그 기간에만 붙고, 비워 두면 인쇄에 나오지 않습니다.
3. 넣지 않을 장은 왼쪽 `차례`에서 표시를 지웁니다.
4. `인쇄 · PDF`를 누르고 인쇄 창에서 프린터나 `PDF로 저장`을 고릅니다. A4 크기이고, 쪽 번호는 Chrome과 Edge에서 나옵니다.

- 긴 표는 앞의 30줄까지만(장비 목록은 60줄) 인쇄됩니다. `Excel` 파일에는 모든 표가 시트로 다 들어 있습니다.
- 관리자는 `표지와 메일`에서 표지에 적을 고객, 회사, 담당자, 연락처와 전기 요금(1kWh)을 적습니다.
- 만든 리포트는 읽는 동안 바뀌지 않습니다. 지금까지의 기록으로 다시 만들려면 `다시 만들기`를 누릅니다.
- 모르는 값은 0으로 적지 않고 비워 두며, 왜 없는지 적습니다. 일부 서버에서만 잰 값도 그렇게 적습니다. 같은 문장이 메일과 Excel 파일에도 있습니다.
- 저장 공간의 사용률은 `df`와 같이 셉니다. 관리자(root)만 쓸 수 있게 남겨 둔 공간은 전체에 넣지 않습니다. 전에 다르게 모은 기록은 새 버전이 처음 볼 때 한 번 맞춥니다.
- Slurm이 응답하지 않은 동안은 계산 노드를 쓸 수 없던 시간으로 셉니다. 몇 시간이었는지 함께 적습니다.

### 긴 기간과 늘릴 때

- 1월 1일부터 12월 31일까지의 리포트는 표지에 `연간 운영 리포트`라고 적습니다.
- 62일 이상의 기간에는 `달마다` 표가 나옵니다. 한 달의 값은 그 달만 고른 리포트와 같습니다. 달이 아직 끝나지 않았거나 절반도 기록되지 않았으면 `일부만 기록됨`이라고 적고, 가장 바빴던 달을 고를 때 빼놓습니다. 여러 달에 걸친 장애는 달마다 세므로, 달의 장애를 더하면 전체보다 많을 수 있습니다. 서버의 전력계를 나중에 연결했으면 그 전의 달에는 GPU의 전력만 더합니다.
- `늘릴 때가 되었나`는 GPU, CPU, 메모리, 저장 공간, UPS와 랙 전원이 넉넉한지, 빠듯한지, 모자란지 근거와 함께 적습니다. 종합 리포트와 `사용량`에 나오고, 기록이 있는 날이 14일은 되어야 판단합니다. 몇 대를 사야 하는지는 적지 않습니다.
- GPU와 CPU는 작업에 95% 이상 준 시간이 전체의 20% 이상이고, 한 시간 넘게 기다린 작업도 20% 이상일 때만 `모자람`입니다. 자주 꽉 찼지만 오래 기다린 작업이 많지 않으면 `빠듯함`입니다. 자리가 있었는데도 작업이 기다린 것은 늘릴 이유가 아니라고 적고, 무엇을 확인할지 알려 줍니다. Slurm이 없으면 사용률만 봅니다.
- 꽉 찬 시간과 기다린 작업은 둘 다 아는 날만 비교합니다. 잰 날이 고른 기간의 절반보다 적으면 `모자람`이라고 하지 않습니다. 설치한 지 얼마 되지 않았으면 잰 날만 들어가게 짧은 기간을 고르세요.
- 점검 중이거나 꺼진 서버의 GPU와 CPU는 빈자리로 보지 않습니다. 그 때문에 자리가 있었는지 알 수 없으면 그렇게 적습니다.
- 한가할 때 급하지 않은 작업으로 빈자리를 채우는 파티션이 있으면 실제보다 꽉 찬 것처럼 보입니다. 이런 클러스터에서는 이 표만으로 사지 마세요.

### 다른 리포트와 메일

화면 위에서 리포트의 종류를 고릅니다.

- `점검 보고서`: 서버, Slurm, GPU, 디스크, 저장 공간, 부품, 온도, 보증, D-aquila 자신이 지금 어떤지 한두 쪽에 적습니다. 결과는 정상, 주의, 고장, 확인 못 함 가운데 하나입니다. `확인 못 함`은 볼 수 없었다는 뜻이고, 보려면 무엇이 필요한지 함께 나옵니다. 전에 보이던 것을 확인하지 못하면 전체 결과도 정상이 아닙니다. 같은 모델의 서버가 네 대 이상이면 서로 비교해서, 메모리, CPU 코어, GPU가 적거나 네트워크가 느린 서버를 `주의`로 적습니다. 의견과 이름을 적어 인쇄한 뒤 서명합니다. [장애를 맡을 수 있는 사람](#장애-맡기와-알림-잠시-멈추기)은 `보관하고 인쇄`로 [번호를 붙여 보관](#보관한-점검-보고서)할 수 있습니다.
- `인수인계서`: 넘겨받은 장비의 일련번호, 그날의 점검 결과, 남은 일을 적고 두 사람이 서명합니다. [아래](#인수인계서)에 설명이 있습니다.
- `장비 현황`: 오늘 있는 장비를 모델별로 세고, 디스크, 버전, 보증을 적습니다. 랙의 자리는 사람이 정해 둔 것만 나옵니다.
- `사용량`: 고른 기간에 누가 얼마나 썼는지 적습니다. Slurm의 작업 기록이 없으면 서버와 저장 공간의 사용률만 나옵니다.

#### 보관한 점검 보고서

- 보관한 보고서에는 제1호, 제2호처럼 번호가 붙습니다. 바꾸거나 지울 수 없고, 오래된 기록을 정리할 때도 지우지 않습니다. [백업](#백업)에도 들어 있습니다. 점검 보고서 화면 아래의 목록에서 다시 열어 인쇄합니다.
- 하나라도 보관하면, 다음 점검은 마지막으로 보관한 점검과 비교합니다. `새로 생김`, `그대로`, `해결`, `확인 못 함`으로 나누고, 몇 번째 점검까지 그대로인지도 적습니다. 메일에도 몇 건인지 나옵니다.
- 지난번에 있던 문제를 지금 볼 수 없으면 해결로 적지 않습니다. 서버가 꺼졌거나 관리 보드가 답하지 않을 때입니다. 다시 볼 수 있을 때까지 다음 점검에도 남습니다.
- 고치지 않았는데 알림만 끝나는 때도 있습니다. 빠진 케이블이나 줄어든 메모리가 일주일이 지나 원래 상태로 받아들여졌거나, 지켜보지 않기로 한 서비스입니다. 이런 것도 해결로 적지 않고 `확인 못 함`에 한 번만 적습니다.
- 메일로 나간 점검 보고서는 보관되지 않습니다. 사람이 `보관하고 인쇄`를 누른 것만 남습니다.

`표지와 메일`에서 종류마다 언제 보낼지 정합니다. 처음에는 모두 꺼져 있습니다.

| 종류 | 고를 수 있는 때 | 담는 것 |
| --- | --- | --- |
| 종합 리포트, 사용량 | 매주 월요일, 매달 1일 | 지난주 또는 지난달, Excel 파일 |
| 점검 보고서 | 매일, 매주 월요일, 매달 1일 | 지금의 상태와 지난번 보고서 뒤에 있었던 일(적어도 하루, 7일, 30일). 제목이 `[정상]`이나 `[확인 필요]`로 시작합니다 |
| 장비 현황 | 매달 1일 | 그날의 장비, Excel 파일 |

- 시각은 서버의 시간대를 따르고, 보통 오전 8시입니다. 받는 사람은 한 번만 적으면 되고, 종류마다 따로 정할 수도 있습니다.
- [장애 알림의 메일 서버](#보내는-메일)를 함께 씁니다. 같은 메일은 두 번 보내지 않습니다. 서버가 꺼져 있었으면 켜진 뒤에 보냅니다: 매일 보내는 것은 12시간, 매주 보내는 것은 이틀, 매달 보내는 것은 4일까지입니다.
- 하루가 넘도록 보내지 못하면 장애 알림으로 알려 줍니다. 메일을 고친 뒤 `지금 시험으로 보내기`를 누르세요.
- 종합 리포트와 사용량에는 사용자 이름이 있으니 받는 사람을 확인하세요.

리포트에 쓰는 값은 `generated/ledger.sqlite3`에 3년 동안 보관합니다. 서버 한 대에 한 해 약 0.3MB입니다.

| 값 | 어디에서 |
| --- | --- |
| 서버가 켜져 있던 시간, 사용률, 전력, 온도 | D-aquila가 1분마다 보고 한 시간씩 모읍니다. |
| 장애 | [장애 알림](#장애-알림)과 같은 기록. D-aquila가 보지 않은 때는 Slurm의 기록(`sacctmgr show event`)에서 가져옵니다. |
| 작업 | 하루가 끝나면 `sacct`와 `sreport cluster utilization`에 한 번 묻습니다. |
| 저장 공간, 디스크 교체 | 날마다의 사용량과, 슬롯마다 바뀐 일련번호 |
| 부품 교체 | 관리 보드가 알려 주는 메모리, 전원 장치, 카드의 [일련번호](#서버-한-대의-모든-것) |

D-aquila를 새로 설치해도 지난 기록이 있으면 가져옵니다. Prometheus와 Slurm accounting에 남아 있는 만큼, 400일 전까지를 뒤에서 천천히 채웁니다. Slurm accounting(slurmdbd)이 없는 클러스터에서는 작업 부분이 비고, 그 이유를 적습니다.

가동률은 Slurm 노드이면 Slurm이 작업에 쓸 수 있던 시간, 다른 서버이면 켜져 있던 시간의 비율입니다. 미리 계획한 점검(MAINT)과 아무도 보지 않은 시간은 빼고 셉니다.

[점검 일정](#점검-일정)이 있거나 알림을 멈춘 동안 서버, 스위치, 전원 장치가 멈춰 있던 시간도 `계획된 작업`으로 따로 세고 가동률에서 뺍니다. 모든 서버를 점검하면서 Slurm만 멈춘 시간도 같습니다. 끝난 뒤 다시 켜지는 15분까지 작업한 시간으로 보고, 그 안에 돌아오면 장애로 세지 않습니다. 작업이 길어져 알림을 한 번 더 멈추면 이어진 작업으로 셉니다. 알림을 멈추기 전에 이미 멈춘 서버는 빼지 않습니다. [서비스 감시](#서비스-감시)의 응답한 시간에서는 작업 시간을 빼지 않습니다. 새 버전을 설치하기 전의 점검은 기록이 없어서 Slurm에 적힌 것만 뺍니다.

장애 목록에는 [장애 보고서](#장애-보고서)에 적은 원인과 한 일이 함께 나옵니다. 급한 장애가 세 건 이상이면 알리기까지, 맡기까지, 해결까지 보통 얼마나 걸렸는지도 나옵니다. 누가 맡았는지는 화면과 Excel 파일에만 있고 인쇄에는 나오지 않습니다.

### 인수인계서

새 클러스터를 넘겨주거나 담당자가 바뀔 때 `리포트`의 `인수인계서`를 엽니다. D-aquila가 지금 본 것으로 초안을 바로 만듭니다.

- 서버, 디스크 상자, 스위치와 전원 장치의 모델과 일련번호, 그날의 점검 결과, 남은 일, 확인하지 못한 것이 들어 있습니다. 사람이 더하는 것은 인수한 날, 두 사람의 이름, 비고, 로고입니다. 고객과 회사는 `표지와 메일`에서 적습니다.
- D-aquila가 본 것만 적습니다. 관리 보드가 답하지 않는 서버의 부품은 넣지 않고, 확인하지 못했다고 적습니다. 성능 시험은 하지 않으므로 적지 않습니다.
- 관리자가 `이대로 보관`을 누르면 번호가 붙고 바꾸거나 지울 수 없습니다. 부품과 디스크를 아직 다 읽지 못했으면 보관되지 않고, 무엇을 기다리는지 나옵니다. 답하지 않거나 로그인을 거절하는 저장소 장비와 서버 관리 보드는 기다리지 않고, 확인하지 못한 것에 이름을 적습니다.
- 보관한 뒤 `Excel`을 누르면 부품과 디스크의 일련번호까지 모두 들어 있는 파일을 받습니다.
- 보관한 문서를 열고 `인수한 날과 달라진 것`을 누르면 그날과 지금을 일련번호로 비교합니다. 교체, 자리 바뀜, 빠짐, 추가됨으로 나누고, 지금 읽을 수 없는 것은 따로 적습니다. 한 서버의 번호가 모두 한꺼번에 다르면 교체로 적지 않고 직접 확인하라고 알려 줍니다.

### 장애 보고서

장애 하나를 A4 한두 장으로 적은 문서입니다. `장애` 화면이나 `리포트` 화면 위쪽의 `장애 보고서`에서 장애를 고르거나, 개요의 알림 목록과 로그 화면에서 `보고서` 버튼을 누르면 바로 열립니다. 언제부터 얼마나 이어졌는지, 멈춘 서버, 실패한 작업, 알림을 보낸 때와 맡은 사람, 그때의 로그와 그래프, 전에도 있었는지, 서버의 모델과 일련번호까지 이미 적혀 있습니다.

1. 원인, 한 일, 다시 생기지 않게 할 일, 확인한 사람을 적습니다. 직접 한 일은 시각과 함께 경과에 더합니다. 적는 동안 저절로 저장됩니다.
2. 5분 안에 함께 시작된 장애는 한 보고서에 들어갑니다. 정전처럼 여러 서버가 같이 멈췄을 때입니다. 30분 안의 다른 장애도 옆에 나오니, 같은 일로 생긴 것만 켜 두세요.
3. 이어지는 장애에 맡은 사람이 없으면 위쪽에서 `제가 볼게요`를 누를 수 있습니다. 보고서를 여는 것만으로는 맡은 것이 되지 않습니다.
4. `인쇄 · PDF`를 누릅니다. `링크 복사`로 주소를 보내면 D-aquila에 로그인할 수 있는 동료가 같은 보고서를 엽니다.

- 아직 이어지는 장애는 중간 보고로 나옵니다.
- 두 사람이 같은 칸을 고치면 어느 글을 남길지 묻습니다. 쓰는 것은 장애 알림을 돌볼 수 있는 사람만 할 수 있고, 다른 운영자는 읽기만 합니다.
- 적은 글과 그때의 기록은 지우지 않고 보관합니다. 로그와 그래프가 사라진 뒤에도 보고서는 그대로 열립니다.
- Slurm accounting, 로그, 그래프가 없으면 그 부분만 빠집니다. 알림은 어떤 방법으로 보냈는지만 적고, 받은 사람의 주소는 적지 않습니다.

## 다른 프로그램에서 읽기

Prometheus, Grafana, Zabbix 같은 프로그램이 D-aquila가 아는 숫자와 지금 있는 장애를 읽어 갈 수 있습니다. 처음에는 닫혀 있고, 관리자가 키를 만들어야 열립니다.

1. `관리/설정`의 `연결`에서 맨 아래 `다른 프로그램에서 읽기`에 프로그램 이름을 적고 `키 만들기`를 누릅니다.
2. 한 번만 보이는 키와, 그 아래의 주소를 프로그램에 적습니다.
3. 프로그램이 처음 읽으면 화면에 바로 나옵니다. 그 뒤로는 마지막으로 읽은 때가 이름 옆에 나옵니다.

키는 프로그램마다 따로 만들고 10개까지 됩니다. D-aquila는 키를 저장하지 않으므로 잃어버리면 빼고 새로 만드세요. 뺀 키는 바로 쓸 수 없습니다. 키로는 아래의 숫자만 읽을 수 있고 아무것도 바꿀 수 없습니다. 한 프로그램이 1분에 60번보다 자주 물으면 잠시 거절합니다. 숫자는 15초마다 새로워지니 1분에 한 번이면 충분합니다.

Prometheus에는 이렇게 적습니다. 키는 파일에 넣어 두고 Prometheus만 읽을 수 있게 하세요.

```yaml
scrape_configs:
  - job_name: d-aquila
    scrape_interval: 60s
    scheme: https
    authorization:
      credentials_file: /etc/prometheus/d-aquila.key
    tls_config:
      ca_file: /etc/prometheus/d-aquila-authority.crt
    static_configs:
      - targets: ["192.0.2.10:8443"]
```

`ca_file`은 D-aquila가 만든 인증서를 쓸 때만 필요합니다. `관리/설정`의 `접속 암호화`에서 내려받은 파일입니다. ([접속 암호화](#접속-암호화)) 접속을 암호화하지 않았다면 `scheme`과 `tls_config`를 빼고 포트를 `8000`으로 적습니다. 암호화한 서버의 8000 포트는 키를 받지 않습니다.

Zabbix에서는 `HTTP agent` 항목을 만들어 주소를 적고, 헤더에 `Authorization`과 `Bearer <키>`를 적습니다. 값마다 이 항목에서 갈라지는 항목(dependent item)을 만들고, 전처리에서 `Prometheus pattern`을 골라 `d_aquila_problems{urgent="yes"}`처럼 적으면 됩니다. 답이 오는지는 이렇게 확인합니다.

```bash
curl --cacert d-aquila-authority.crt -H "Authorization: Bearer $(cat d-aquila.key)" https://192.0.2.10:8443/metrics
```

| 이름 | 뜻 |
| --- | --- |
| `d_aquila_info` | 클러스터의 이름과 D-aquila의 버전 |
| `d_aquila_last_look_timestamp_seconds` | 장애가 있는지 마지막으로 살펴본 때 |
| `d_aquila_problems` | 지금 있는 장애의 수. `urgent="yes"`가 급한 장애 |
| `d_aquila_problems_by_kind` | 장애의 종류(`kind`)와 서버(`server`)마다 지금 있는 장애의 수. 500줄까지 |
| `d_aquila_problem_since_timestamp_seconds` | 같은 종류와 서버에서 장애가 시작한 때. 여럿이면 가장 먼저 시작한 때 |
| `d_aquila_nodes`, `d_aquila_servers`, `d_aquila_jobs` | Slurm 노드, 모든 서버, 작업의 수. 상태(`state`)별 |
| `d_aquila_cpu_usage_percent`, `d_aquila_gpu_usage_percent`, `d_aquila_memory_usage_percent` | 사용률 |
| `d_aquila_cpus`, `d_aquila_gpus`, `d_aquila_memory_bytes` | 전체 양 |
| `d_aquila_cpus_allocated`, `d_aquila_gpus_allocated` | Slurm이 작업에 나눠 준 양 |
| `d_aquila_storage_usage_percent`, `d_aquila_storage_bytes` | 저장 공간의 사용률과 크기 |
| `d_aquila_disks`, `d_aquila_parts` | 디스크와 서버 부품의 수. 정상(`ok`), 이상 징후(`warn`), 고장(`failed`) |
| `d_aquila_hottest_celsius`, `d_aquila_power_watts` | 가장 뜨거운 서버의 온도, 전력 |

- 재지 못한 값은 0으로 적지 않고 줄을 뺍니다. 5분 넘게 클러스터를 살펴보지 못하면 장애의 수도 빠지므로, 값이 없을 때도 알리게 해 두세요.
- 장애는 화면에서와 같이 셉니다. 한 서버에서 같은 종류의 장애가 여럿이거나 한 디스크 상자에서 디스크가 여럿 고장 나면 한 건입니다. 방금 시작해 아직 확실하지 않은 것은 빼고, 알림을 멈춘 곳의 장애는 넣습니다. 다른 클러스터의 장애는 그 클러스터의 D-aquila에서 읽으세요.
- 장애의 제목과 설명, 맡은 사람은 나가지 않습니다. 종류는 `node.down`(노드 꺼짐), `server.down`(서버 응답 없음), `disk.failed`(디스크 고장과 이상 징후), `disk.full`(저장 공간이 거의 참), `storage.down`(저장소 서버 응답 없음), `slurm.down`(Slurm 응답 없음)처럼 짧은 이름입니다. `server`가 비어 있으면 서버 하나의 일이 아닙니다. 함께 쓰는 저장소 두 곳이 가득 차면 `d_aquila_problems_by_kind{kind="disk.full",server=""}`가 2가 됩니다.

## 3D 랙

하드웨어 화면은 클러스터의 서버를 스스로 찾아 3D 랙에 그립니다. 따로 입력할 것은 없습니다. 로그인한 사람은 모두 볼 수 있습니다. 일반 사용자에게 보이지 않게 하려면 [사람과 권한](#사람과-권한)의 표에서 `3D 랙 보기`의 `그 밖의 계정` 칸을 끄세요.

| 그림 | 알아내는 곳 |
| --- | --- |
| 서버 | Slurm 노드, Lustre 저장소 서버, node_exporter가 있는 다른 서버, D-aquila가 설치된 서버 |
| 높이(U) | node_exporter가 알려 주는 서버 모델. 모르는 모델은 GPU 수로 추정하고 "추정"이라고 표시 |
| GPU | 장마다 사용률, 온도, 전력 ([GPU 측정 프로그램](#gpu-측정-프로그램)) |
| 디스크 | 칸마다 상태. 고장 난 디스크만 붉게 보임 ([디스크와 저장소 장비](#디스크와-저장소-장비)). 상태를 모르면 개수만 그림 |
| 저장소 장비와 디스크 상자 | 서버에 연결한 상자(JBOD)와 컨트롤러가 따로 있는 장비. 찾는 대로 랙에 들어감 |
| 막대, 색 | CPU와 메모리 사용률, 노드 상태 |
| 전력 | 서버의 관리 보드나 전력계. 없으면 GPU 전력만 더하고 그렇게 표시 ([전력과 온도](#전력과-온도)) |
| 랙과 자리 | 관리자가 정한 자리, `r03-n07`이나 `rack2-gpu01` 같은 노드 이름, Slurm의 leaf 스위치 차례로 봄. 나머지는 이름 순서대로 아래부터 채움 |
| 랙 높이 | 서버가 한 대뿐이어도 42U. 관리자가 편집에서 랙마다 바꿀 수 있음 |
| 앞면 LED | 위에서부터 전원, 상태, 디스크, 네트워크. 상태 LED는 노드 상태의 색이고, 디스크와 네트워크 LED는 CPU와 GPU가 바쁠수록 자주 깜박임 |

끌면 돌아가고, 휠이나 두 손가락으로 확대됩니다. 랙 이름을 누르면 그 랙으로 다가가고, 서버를 누르면 사양과 상태가 나옵니다. 랙의 양쪽 옆면은 다산 로고가 새겨진 패널입니다. 로고는 `assets/dasan-logo.png`에서 가져옵니다.

계속 멀어지면 바닥이 둥글게 말려 랙이 서 있는 행성이 되고, 더 멀어지면 독수리자리(Aquila)에서 가장 밝은 별이 됩니다. 그 둘레의 작은 별은 서버 한 대씩입니다. 색은 서버의 상태이고, CPU를 많이 쓸수록 큽니다. 두 번 누르거나 `전체 보기`를 누르면 랙으로 돌아옵니다.

### 서버 이름 바꾸기

관리자는 화면에 보이는 서버 이름을 바꿀 수 있습니다. D-aquila 안에서만 쓰는 이름이라 서버의 실제 이름과 Slurm의 노드 이름은 바뀌지 않습니다. 한 곳에서 바꾸면 라이브 클러스터, 3D 랙, 노드 화면, 그래프에 모두 같은 이름으로 보입니다.

- 개요 화면의 라이브 클러스터에서 `이름 바꾸기`를 누르고, 바꿀 서버를 누릅니다.
- 하드웨어 화면에서 서버를 고르고 `이름 바꾸기`를 누릅니다.

이름을 비우고 저장하면 원래 이름으로 돌아갑니다. 실제 이름은 마우스를 올렸을 때와 서버의 자세한 정보에 함께 나옵니다. 장애 알림은 서버를 바로 찾을 수 있도록 실제 이름으로 보냅니다.

### 보기와 편집

처음에는 항상 보기입니다. 관리자에게만 보기/편집 버튼이 나옵니다. 다른 역할에도 주려면 `랙 배치와 서버 이름 바꾸기` 권한을 켜세요. 편집으로 바꾸면 다음을 할 수 있습니다.

- 서버를 끌어서 같은 랙의 다른 칸이나 다른 랙으로 옮기기. 다른 서버 위에 놓으면 자리를 바꿉니다.
- 서버를 더블클릭해 화면에 표시할 이름 정하기. Slurm의 노드 이름은 바뀌지 않습니다.
- 서버 높이를 직접 정하기, 자동 위치로 되돌리기
- 랙 더하기와 지우기, 랙 이름, 높이, 전력 용량

저장하면 모든 사람에게 같은 배치로 보입니다. 옮기지 않은 서버는 계속 자동으로 놓이므로, 새 노드가 생겨도 그대로 두면 됩니다. 배치는 `generated/d-aquila-config.json`에 저장됩니다.

## 화면 언어

위쪽 막대와 로그인 화면의 지구본 버튼(EN, 한국어)으로 화면 전체를 한국어나 영어로 바꿉니다. 처음에는 영어이고, 고른 언어는 그 브라우저가 기억합니다. 다른 사람의 화면은 바뀌지 않습니다.

| 글 | 언어 |
| --- | --- |
| 메뉴, 버튼, 안내, 오류 메시지 | 화면에서 고른 언어 |
| 장애 알림(메일, Teams, 텔레그램, Slack) | `관리/설정`의 `장애 알림`에서 고른 `알림에 쓸 언어` |
| 작업 실패 메일, Jupyter 작업이 남기는 안내 | 작업을 제출할 때의 화면 언어 |

작업, 노드, 랙처럼 사람이 붙인 이름과 로그 원문, Slurm이 직접 내놓는 메시지는 번역하지 않습니다.

## 장애 알림

화면을 열어 두지 않아도 D-aquila가 30초마다 클러스터를 확인하고, 장애가 시작될 때 한 번, 해결될 때 한 번 알립니다. `관리/설정`의 `장애 알림`에서 다섯 가지를 차례로 정합니다.

1. `어디로 받을까요?` 메일, Teams, 텔레그램, Slack 가운데 쓸 것을 눌러서 채웁니다. 여러 가지를 함께 써도 됩니다. 곳마다 `모든 장애`와 `급한 장애만` 가운데 하나를 고릅니다. 받을 장애의 종류가 다른 곳은 `받는 곳 더하기`로 따로 둡니다. ([받는 곳 더하기](#받는-곳-더하기))
2. `무엇을 알릴까요?` 아래 장애 가운데 받을 것을 켭니다. GPU 온도(60~100°C, 보통 85), 저장 공간(50~99%, 보통 90), 서버실 온도(20~45°C, 보통 32)는 몇부터 장애로 볼지 바꿀 수 있습니다. 화면과 리포트도 이 값을 따릅니다. 급하지 않은 알림은 아침에 모아서 받을 수도 있습니다.
3. `아무도 맡지 않으면` 급한 장애를 한 번 더 알릴지, 그다음에 누구에게 알릴지 정합니다. ([아무도 맡지 않을 때](#아무도-맡지-않을-때))
4. `이 서버가 꺼졌을 때` 꺼진 동안에도 알고 싶으면 신호를 보낼 주소를 적습니다. ([D-aquila 서버가 꺼졌을 때](#d-aquila-서버가-꺼졌을-때))
5. `시험 알림 보내기`를 눌러 도착하는지 봅니다. 보내지 못하면 이유가 나옵니다.

| 장애 | 급함 | 알리는 때 |
| --- | --- | --- |
| 노드 꺼짐 (`node.down`) | 예 | Slurm이 노드를 꺼짐이나 응답 없음으로 표시할 때. 서버는 켜져 있으면 `Slurm에서만 꺼짐`이라고 적습니다. |
| 노드 점검 상태 (`node.drain`) | | 노드가 점검 상태(drain)나 오류 상태일 때 |
| 서버 응답 없음 (`server.down`) | 예 | Slurm을 쓰지 않는 서버(파일 서버, 로그인 서버 등)의 측정 프로그램이 모두 멈추고 서버 자신도 답하지 않을 때. 서버가 답하면 `측정 프로그램 중단`으로만 알립니다. |
| 서버의 서비스 멈춤 (`service.failed`) | 일부만 | 서버에서 돌고 있던 서비스가 멈췄을 때 ([서버의 서비스와 폴더](#서버의-서비스와-폴더)). 로그인, Slurm, 계정, 파일 공유에 쓰는 서비스만 급한 장애입니다. |
| 서버가 저절로 다시 켜짐 (`server.restarted`) | | 정상으로 끈 기록 없이 다시 켜졌을 때. 한 번만 알립니다. |
| 서버의 메모리가 모자람 (`memory.out`) | | 서버의 메모리가 바닥나 Linux가 프로그램을 강제로 끝냈을 때 |
| Slurm 응답 없음 (`slurm.down`) | 예 | Slurm 명령이 실패할 때. 지난 작업을 기록하는 서비스(slurmdbd)만 5분 넘게 답하지 않으면 급하지 않은 장애로 알립니다. Slurm을 지웠다면 하루 뒤에 저절로 끝납니다. 바로 끝내려면 `관리/설정`의 `연결`에서 `목록에서 빼기`를 누르세요. 따로 쓰던 Prometheus를 없앴을 때도 같은 곳에서 뺍니다. |
| GPU 고장 또는 사라짐 (`gpu.failed`) | 고장만 | GPU가 하드웨어 오류(Xid)를 알리거나, 메모리를 더 고칠 수 없거나, 전에 있던 GPU가 보이지 않을 때. [드라이버를 바꾼 뒤 다시 켜지 않은 서버](#서버의-서비스와-폴더)는 급하지 않은 것으로 ([GPU, 서버실, 케이블, 시계](#gpu-서버실-케이블-시계)) |
| GPU 85°C 이상 (`gpu.hot`) | | GPU가 85°C 이상일 때. 80°C 아래로 내려가면 해결로 봅니다. |
| 서버실이 너무 더움 (`room.hot`) | 예 | 서버로 들어가는 공기가 여러 서버에서 32°C 이상일 때. 30°C 아래로 내려가면 해결로 봅니다. |
| 저장 공간 90% 이상 (`disk.full`) | | node_exporter가 있는 모든 서버의 디스크와 함께 쓰는 저장소를 90% 이상 썼을 때. 88% 아래로 내려가면 해결로 봅니다. 여러 서버가 함께 쓰는 저장소(NFS 등)는 한 번만 알립니다. Lustre는 전체에 자리가 있어도 디스크(OST) 하나나 파일 수가 90% 이상이면 알립니다. 연결된 저장소가 아예 응답하지 않으면 급한 장애로 알립니다. |
| 저장소 서버 응답 없음 (`storage.down`) | 예 | Lustre 저장소의 서버가 응답하지 않거나 저장소가 이 서버에서 끊겼을 때. 여러 서버가 함께 쓰는 저장소(NFS 등)가 응답하지 않을 때. 이 서버가 켜질 때마다 연결하던 디스크나 저장소(`/etc/fstab`)가 빠져 있을 때. 다른 서버에서도 [폴더](#서버의-서비스와-폴더)가 빠지면 알립니다. 어느 서버든 디스크에 오류가 생겨 읽기 전용으로 바뀌었을 때 |
| 디스크 고장과 이상 징후 (`disk.failed`) | 고장만 | 디스크가 고장 났거나 곧 고장 날 것 같을 때 ([디스크와 저장소 장비](#디스크와-저장소-장비)). 디스크 여러 개나 상자 전체가 한꺼번에 사라졌을 때와, RAID나 ZFS에 디스크가 빠져 있는데 어느 슬롯인지 모를 때도 알립니다. 아직 쓸 수 있는 디스크의 이상 징후는 급한 장애가 아닙니다. |
| 서버 부품 고장과 이상 징후 (`part.failed`) | 고장만 | 팬, 전원 장치, 메모리 같은 서버 부품이 고장 났거나 이상이 있을 때 ([서버 부품과 하드웨어 기록](#서버-부품과-하드웨어-기록)). [메모리 오류가 나거나 메모리가 줄었을 때](#메모리-오류와-전송-오류)도 알립니다. |
| 네트워크 연결이 끊기거나 느려짐 (`link.down`) | 일부만 | 전에 연결되어 있던 포트가 끊기거나 전보다 느릴 때. 서버의 연결이 자꾸 끊겼다가 붙거나 [전송 오류](#메모리-오류와-전송-오류)가 늘 때. 스위치를 더하면 [스위치의 포트](#스위치와-전원-장치)도 봅니다. InfiniBand가 끊겼을 때와, 스위치에서 서버나 다른 스위치로 가는 연결이 끊겼을 때만 급한 장애입니다. |
| 정전과 UPS 이상 (`ups.power`) | 정전과 고장만 | UPS가 정전으로 배터리를 쓸 때, 배터리나 UPS에 이상이 있을 때, UPS나 랙 전원 장치를 한계 가까이 쓸 때 ([스위치와 전원 장치](#스위치와-전원-장치)). 이 줄부터 세 줄은 장비를 더하면 나옵니다. |
| 스위치와 전원 장치의 고장 (`gear.failed`) | 고장만 | 스위치, UPS, 랙 전원 장치의 팬, 전원 장치, 온도 등에 이상이 있을 때 |
| 스위치와 전원 장치 응답 없음 (`gear.down`) | 예 | 스위치, UPS, 랙 전원 장치의 관리 주소가 답하지 않을 때. 장비가 D-aquila의 계정을 거절하면 급하지 않은 장애로 알립니다. |
| 서버 시계가 틀림 (`clock.wrong`) | | 서버의 시각이 30초 넘게 어긋날 때 |
| 측정 프로그램 중단 (`target.down`) | | Prometheus나 측정 프로그램(exporter)이 멈췄을 때 |
| 다른 클러스터의 소식 끊김 (`cluster.silent`) | 예 | [연결된 클러스터](#여러-클러스터)에서 5분 동안 소식이 없을 때. 클러스터를 연결하면 나옵니다. |
| 다른 클러스터의 장애 (`cluster.problem`) | 거기서 급한 것만 | 연결된 클러스터가 장애를 전해 올 때. `이 클러스터의 장애도 여기서 알리기`를 켜면 나옵니다. |
| D-aquila 자체의 문제 (`aquila.trouble`) | 예 | 메일이나 메신저 하나가 30분 넘게 알림을 받지 않을 때(켜 둔 다른 방법으로 알립니다). D-aquila가 기록이나 [사본](#백업)을 남기지 못할 때, 설정 파일이 깨졌을 때, 리포트 메일을 하루 넘게 보내지 못할 때, [접속을 암호화](#접속-암호화)하지 못할 때, 인증서가 14일 안에 끝날 때. 서버, 저장소, 디스크 가운데 하나를 15분 넘게 새로 확인하지 못할 때도 알리며, 이것은 급한 장애가 아닙니다. |
| D-aquila 서버가 꺼졌다 켜짐 (`aquila.off`) | 예 | 이 서버가 꺼졌다 켜졌거나 D-aquila가 10분 넘게 멈췄다가 다시 시작했을 때 |
| 감시하는 서비스 이상 (`service.down`) | 고른 대로 | [서비스 감시](#서비스-감시)에 더한 웹 화면이나 포트가 정한 시간(처음에는 3분) 동안 답하지 않거나 오류를 낼 때 |
| 서비스 인증서 기간이 끝남 (`service.certificate`) | 7일 전부터 | 지켜보는 서비스의 인증서가 끝나기 30일, 14일, 7일, 1일 전과 끝났을 때 |
| 정기 작업 소식 없음 (`task.late`) | 고른 대로 | 정기 작업이 끝났다는 신호가 정한 시간까지 오지 않을 때 |
| 정기 작업 실패 (`task.failed`) | 고른 대로 | 정기 작업이 실패를 알려 왔을 때 |
| 장비 보증이 곧 끝남 (`warranty.ends`) | | [장비 보증](#장비-보증)이 끝나기 90일, 30일, 7일 전과 끝나는 날 아침 9시에 한 번씩 |

괄호 안의 이름은 Webhook에 `kind`로 적히는 이름입니다. Teams, 텔레그램, Slack은 처음에 `급한 장애만`으로 되어 있습니다. 이미 쓰고 있던 곳은 업데이트해도 전처럼 모든 장애를 받습니다.

전체 설치에서는 작업 제출과 취소, 승인 요청과 결과도 골라서 받을 수 있습니다. 처음에는 모든 장애와 승인 요청이 켜져 있습니다.

늘 거의 차 있는 저장 공간은 기준을 따로 정할 수 있습니다. 개요, `리소스`, 서버 화면에 있는 그 저장 공간의 `알림 기준`을 눌러 다른 값을 적거나 `알리지 않기`를 고릅니다. 화면의 색, `지금 확인할 것`, 리포트, 점검 보고서도 그 기준을 따릅니다. `알리지 않기`를 골라도 저장 공간이 응답하지 않거나 쓸 수 없게 되면 알리고, 점검 보고서에는 정상이 아니라 `알리지 않기로 한 저장 공간`이라고 나옵니다. 따로 정한 곳은 `장애 알림`의 `얼마부터 장애로 볼까요?` 아래에 모여 있고, 거기서 되돌립니다. 공유 저장 공간의 파일 서버에 나중에 측정 프로그램을 설치하면, 그때부터는 파일 서버의 디스크로 보고 그 디스크의 기준을 따릅니다. 이 목록에 그렇게 나오면 파일 서버의 디스크에서 기준을 다시 정하세요.

알림이 너무 많이 오지 않게 다음 규칙을 지킵니다.

- 2분 넘게 이어진 장애만 알립니다. 정전은 1분, GPU, 서버실, 네트워크 연결은 5분, 시계는 10분, 측정 프로그램과 서버, 스위치와 전원 장치의 응답 없음은 5분 30초입니다. 노드가 꺼지면 측정 프로그램도 함께 멈추므로, 꺼진 노드의 측정 프로그램은 따로 알리지 않습니다. 서버가 답하는지는 D-aquila가 설치된 서버에서 측정 프로그램의 포트와 SSH(22) 포트로 연결해 봅니다. 관리 보드가 전원 상태를 알려 주면 꺼진 노드와 서버의 알림에 함께 적습니다.
- 비슷한 때 시작된 장애는 한 통으로 묶습니다. 이상 징후를 보이던 디스크가 고장 나는 것처럼 하나가 더 나빠지면 한 건으로 셉니다.
- 해결된 것을 확인했을 때만 끝난 것으로 봅니다. 서버가 꺼져 있거나 온도가 두 기준 사이에 있어 알 수 없는 동안에는 장애가 그대로 남습니다.
- 장비를 목록에서 빼면 `해결`이 아니라 `알림 끝`이라고 알립니다. 30일 동안 아무도 상태를 알 수 없는 장애도 그렇게 끝냅니다.
- 한 시간 안에 같은 장애가 되풀이되면, 30분 동안 조용해야 해결로 알립니다.
- Slurm 유지 보수 예약(MAINT) 중인 노드와 절전으로 꺼진 노드는 알리지 않습니다. Slurm이 다시 켜는 중인 노드도 꺼짐으로 세지 않고, 끝내 켜지지 않아 Slurm이 꺼짐으로 표시하면 그때 알립니다. 예약 중에는 그 노드의 디스크, 부품, GPU, 온도도 알리지 않습니다. 예약 중에 Slurm이 멈추거나 D-aquila가 다시 시작해도 Slurm이 마지막으로 알려 준 대로 3일 동안은 그대로 둡니다.
- 4시간 전에 알린 급한 장애가 아침 9시에도 남아 있으면 그 장애를 알린 곳에 한 통으로 다시 알립니다. `무엇을 알릴까요?`에서 끌 수 있습니다.
- D-aquila를 다시 시작해도 이미 알린 장애를 또 알리지 않습니다.
- 메일 서버나 메신저가 받지 않으면 간격을 늘려 가며 다시 보냅니다. 한 곳이 늦게 답해도 서버를 살피는 일과 다른 곳의 알림은 멈추지 않습니다. 그동안 시작해서 끝난 장애와 승인 요청도 하루 안에 다시 연결되면 보냅니다.
- 절전으로 꺼 둔 노드를 Slurm이 켜는 동안에는 답하지 않아도 알리지 않습니다. 끝내 켜지지 않으면 Slurm이 꺼짐으로 표시하고, 그때 알립니다.
- 휴대폰에서 보는 Teams, 텔레그램, Slack에는 한 번에 열 가지까지만 적고, 나머지는 몇 건인지만 적습니다.

### 받는 곳 더하기

저장소 담당자에게는 저장소 장애만, 당직자의 Slack에는 급한 장애만 보내는 것처럼 받는 곳을 20군데까지 더할 수 있습니다. 이름을 붙이고, 메일 주소나 다른 Teams, Slack, 텔레그램 대화방을 정한 뒤, 여섯 가지 종류 가운데 받을 것을 켭니다.

- 보내는 메일과 텔레그램 봇은 위에서 정한 것을 함께 씁니다. 받는 사람을 비워 두고 더한 곳에만 보내도 됩니다.
- 위의 방법으로 이미 받는 주소를 또 적으면 같은 알림을 두 번 받습니다.
- 작업 제출과 승인 알림은 더한 곳에는 보내지 않습니다.
- 켜 둔 장애인데 받을 사람이 없는 종류가 있으면 `장애 알림`과 점검 보고서에 나옵니다.

### 알림이 가는 길

장애가 오래 없으면 그사이 메일 비밀번호가 바뀌었어도 아무도 모릅니다. 그래서 알림이 가는 길도 살펴봅니다.

- 받는 방법마다 마지막으로 보낸 때가 `장애 알림`과 점검 보고서에 나옵니다.
- 하루에 한 번, 오전 9시가 지나면 메시지를 보내지 않고 연결만 확인합니다. 메일은 로그인까지, 텔레그램은 봇과 대화방이 있는지 봅니다. 그날 이미 보낸 알림이 있으면 확인하지 않습니다. Teams와 Slack은 메시지를 보내지 않고는 알 수 없어서 확인하지 않습니다.
- 두 번 잇달아 실패하면 `알림이 나가지 않음`이라는 장애로 다른 길에 알립니다. 연결되지 않으면 한 시간 뒤에 다시 해 보고, 비밀번호가 거절되면 계정이 잠기지 않게 다음 날 다시 해 봅니다.
- `이 서버가 꺼졌을 때`의 `이상이 없어도 알리기`를 켜면 매주 월요일이나 매달 1일 아침 9시에 메일과 메신저로 한 통을 보냅니다. 서버 수, 이어지는 장애, 지난 7일 동안 보낸 알림 수를 적습니다. 그 시간에 보내지 못했으면 나흘 안에 낮 시간(9시~18시)에 보내고, 새로 적은 주소는 다음 차례부터 받습니다. 처음에는 꺼져 있습니다. 이 알림이 오지 않으면 D-aquila가 멈췄거나 알림을 보내지 못하는 것입니다.

`장애 알림`의 5번에 있는 `실제처럼 시험하기`는 알림 훈련입니다. 고른 서버가 꺼진 것처럼 꾸며서 실제 장애와 같은 길로 알리고, 누군가 `장애` 화면에서 `제가 볼게요`를 누르면 1~2분 뒤에 끝납니다. 아무도 누르지 않으면 15분 뒤에 끝나고, 시작한 화면이나 `장애` 화면에서 멈출 수도 있습니다.

- 시작하기 전에 누가 메시지를 받는지 화면에 나옵니다. 그사이 받을 곳이 바뀌면 시작하지 않습니다.
- 모든 메시지의 제목이 `[훈련]`으로 시작합니다. 맡은 사람이 없어도 한 번 더 알리거나 다음 사람에게 알리지 않고, 장애 목록과 리포트에도 세지 않습니다. 마지막 훈련이 어땠는지는 `장애 알림`과 점검 보고서에 나옵니다.
- 받지 못한 곳이 있으면 실제 알림도 가지 않습니다. 이때는 평소처럼 `알림이 나가지 않음` 장애로 알려 드립니다.

### 장애 맡기와 알림 잠시 멈추기

관리자와 운영자는 `장애` 화면에서 두 가지를 할 수 있습니다. 서버 하나의 알림은 그 장애의 `알림 멈추기`로 바로 멈춥니다.

- `제가 볼게요`: 누가 보고 있는지 이름과 함께 나오고, 그 장애는 다시 알리지 않습니다. [장애 보고서](#장애-보고서) 화면의 위쪽에도 같은 버튼이 있습니다. 그 장애를 알린 Teams, 텔레그램, Slack에는 누가 맡았는지 한 번 알리고, 맡기를 취소하면 그것도 알립니다. 메일로는 보내지 않습니다.
- `알림 잠시 멈추기`: 서버 하나나 전체의 알림을 1시간, 내일 아침 9시, 또는 고른 날(30일까지)까지 멈춥니다. 때가 되면 저절로 다시 켜집니다. 그동안 시작된 장애는 화면과 기록에 그대로 나오고, 그때까지 남아 있으면 알립니다. 이미 알린 장애가 해결되면 멈춘 동안에도 알립니다.

D-aquila 서버가 꺼졌다 켜졌다는 알림과 살아 있다는 신호는 멈추지 않습니다. 누가 언제 맡고 멈췄는지는 [변경 기록](#변경-기록)에 남습니다.

### 점검 일정

서버를 끄고 점검하거나 업데이트할 날을 미리 적어 둡니다. 그 시간이 되면 알림이 저절로 멈추고, 끝나면 저절로 다시 켜집니다. `장애` 화면의 `점검 일정 잡기`에서 관리자와 운영자가 정합니다.

- 서버는 몇 대만 고르거나 모두 고를 수 있습니다. 랙째 고르거나 `gpu[01-16]`처럼 적어도 됩니다.
- 한 번(7일까지), 매주 고른 요일, 매달 몇째 무슨 요일로 정합니다. 되풀이하는 점검은 한 번에 24시간, 한 주에 모두 72시간까지입니다. 마지막으로 저장한 날부터 1년이 지나면 끝나니, 계속하려면 다시 저장하세요.
- 다음 점검은 개요의 `알림` 아래에 나옵니다. 점검하는 동안에는 모든 화면 맨 위에 어느 서버를 언제까지 점검하는지 나옵니다. 일반 사용자에게는 언제까지 서버를 쓰지 못할 수 있는지만 나옵니다.
- 이번 한 번만 쉬려면 `다음 번 건너뛰기`, 일찍 끝났으면 `지금 끝내기`를 누릅니다.
- 끝난 뒤 15분 동안은 서버가 다시 켜지기를 기다립니다. 그래도 답하지 않거나 고장 난 것이 있으면 한 번에 묶어서 알립니다. 점검 전에 이미 알려 드린 장애도 그대로 남아 있으면 다시 알립니다. 모두 정상이면 아무것도 보내지 않습니다.
- 점검하는 동안 요일이나 시각을 바꿔도 하고 있는 점검은 끝나지 않습니다. 건너뛰기로 한 날은 일정을 바꿔도 그대로 건너뜁니다.
- **모든 서버와 장비를 고르면** 공유 저장소, 서버실 온도와 정전, [서비스 감시](#서비스-감시)와 [정기 작업](#정기-작업)의 알림도 멈춥니다. 서버 몇 대만 고르면 이런 알림은 그대로 옵니다.
- 점검하는 동안 생긴 장애도 화면과 기록에는 그대로 나옵니다. D-aquila는 서버를 끄거나 켜지 않습니다.

[리포트](#리포트)의 가동률은 점검한 시간을 빼고 셉니다.

### 아무도 맡지 않을 때

급한 장애를 알렸는데 아무도 `제가 볼게요`를 누르지 않고 장애가 이어지면, 먼저 알린 곳에 한 번 더 알립니다. 기다리는 시간은 15분, 30분, 1시간, 2시간 가운데 고릅니다. 새로 설치하면 30분이고, 전에 설치한 서버에서는 켤 때까지 다시 알리지 않습니다.

그래도 맡은 사람이 없으면 한 사람에게 더 알릴 수 있습니다. 이름, 메일 주소나 텔레그램 대화방, 더 기다릴 시간을 적고 `이 사람에게 시험 알림 보내기`로 확인하세요. 해결되면 이 사람에게도 알립니다.

- 각각 한 번만 알리고, 여러 건이면 한 통으로 묶습니다.
- 맡은 장애, 알림을 멈췄거나 점검하는 서버, 유지 보수 예약 중인 노드는 다시 알리지 않습니다. 맡기를 취소하거나 멈춘 시간이 끝나면 그때부터 다시 기다립니다.
- 연결된 클러스터의 장애는 그곳에서 아무도 맡지 않았을 때만 다시 알립니다. 그 클러스터의 D-aquila가 이 버전보다 오래되었으면 알 수 없어서 다시 알리지 않습니다.
- 언제 다시 알렸고 누구에게 더 알렸는지는 장애 보고서의 경과에 남습니다.

### 밤에는 급한 것만 받기

`무엇을 알릴까요?`에서 `급하지 않은 알림은 아침에 모아서 받기`를 켭니다. 처음에는 꺼져 있습니다. 켜면 밤 10시부터 아침 8시까지이고 시각은 바꿀 수 있습니다. `주말에도 기다리기`를 켜면 토요일과 일요일에는 하루 종일 기다립니다.

- 급한 장애는 밤에도 바로 알립니다.
- 급하지 않은 장애는 아침까지 이어질 때만 한 통으로 알립니다. 그 전에 끝난 것은 보내지 않지만 `장애` 화면과 기록에는 남습니다.
- 서버가 저절로 다시 켜진 일이나 메모리가 모자랐던 일은 한 번 생기고 끝나므로, 밤에 생겨도 아침에 알립니다.
- 사람이 하는 일인 작업 제출과 승인 알림은 기다리지 않습니다.

### GPU, 서버실, 케이블, 시계

이미 모으고 있는 값으로 압니다. 노드에 새로 설치할 것은 없습니다. 전에 있던 것이 없어졌을 때만 알리므로, 처음부터 비어 있던 포트나 GPU가 없는 서버는 알리지 않습니다.

- GPU의 고장은 [GPU 측정 프로그램](#gpu-측정-프로그램)이 알려 줍니다. AMD GPU는 그 프로그램이 정상이 아니라고 하면 고장으로 알립니다.
- NVIDIA GPU는 오류 번호(Xid)로 압니다. 사용자 프로그램이 낸 오류(Xid 13, 31, 43, 45 등)는 알리지 않습니다. 고장을 뜻하는 번호는 급한 장애이고, 나머지는 이상 징후입니다. 이 값은 서버나 dcgm-exporter를 다시 시작할 때까지 남으므로, 장애도 그때 끝납니다. 이상 징후는 7일이 지나도 끝납니다.
- GPU 수는 서버마다 가장 많았던 수를 기억합니다. MIG로 나눈 GPU는 한 장으로 셉니다. 측정 프로그램은 답하는데 GPU가 하나도 보이지 않으면 드라이버 문제일 때가 많아서 급하지 않은 장애로 알립니다.
- 서버실 온도는 관리 보드(BMC)나 ipmi_exporter가 잰 흡기 온도입니다. 세 대 이상이면 가운데 값을 보므로, 한 대만 뜨거울 때는 알리지 않습니다. 둘 다 없으면 서버실 온도는 알 수 없습니다.
- 케이블은 node_exporter가 알려 줍니다. InfiniBand는 `ib0` 같은 네트워크 카드(IPoIB)가 있는 서버에서만 봅니다. 답하지 않는 서버의 케이블은 알 수 없습니다.
- 일부러 GPU나 케이블을 뺐다면 그대로 두세요. 7일이 지나면 지금 상태를 정상으로 봅니다.
- 여러 서버의 시계가 똑같이 어긋나면, 시계를 비교하는 D-aquila 서버가 틀린 것으로 보고 한 건으로 알립니다.

### 메모리 오류와 전송 오류

이것도 node_exporter가 이미 모으고 있는 값으로 압니다. 5분마다 확인하므로 알림이 조금 늦을 수 있습니다. 멈췄다가 다시 나는 오류라서, 한동안 조용해야 해결로 봅니다. 서버가 꺼져 있는 동안은 조용한 시간으로 세지 않습니다.

- 메모리에서 고치지 못한 오류가 나면 급한 장애로 알립니다. 저절로 고친 오류는 7일 가운데 3일 이상 났을 때만 이상 징후로 알립니다. 둘 다 7일 동안 새 오류가 없으면 끝납니다. D-aquila가 꺼져 있던 동안 난 오류는 다시 켜진 뒤에 알립니다. 서버의 관리 보드가 메모리 모듈의 고장을 알리면 그 알림만 남깁니다. 메모리의 오류를 세지 않는 서버도 있습니다. 몇 대가 세는지는 점검 보고서에 나옵니다. 어느 메모리 모듈인지는 서버의 관리 보드에서 확인하세요.
- 서버의 메모리가 전보다 3%, 3GB 이상 줄면 알립니다. CPU 코어도 함께 줄었으면 프로세서를 확인하라고 적습니다. 일부러 뺐다면 7일 뒤에 지금 크기를 정상으로 봅니다. 가상 서버는 보지 않습니다.
- 서버의 네트워크 연결이 한 시간에 5번 이상 끊겼다가 붙거나, 오가는 데이터가 15분 동안 계속 깨지면(100개 이상, 이더넷은 전체의 0.01% 이상) 알립니다. 스위치의 포트와 같은 기준입니다. 하루 동안 조용하면 끝납니다. 케이블을 빼 두었거나 카드를 바꿔서 그 포트를 하루 동안 쓰지 않아도 끝납니다. 스위치가 같은 연결을 이미 알렸으면 다시 알리지 않습니다. 서버 쪽을 먼저 알린 뒤에 스위치의 포트에서도 같은 문제가 보이면 두 건으로 나옵니다.
- 서버 세 대 이상에서 함께 생기면 한 건으로 알립니다. 이때는 스위치부터 확인하세요.

### Teams, 텔레그램, Slack

만드는 방법은 화면에도 차례로 나옵니다. 이 서버에서 인터넷으로 나갈 수 있어야 합니다.

| 메신저 | 미리 할 일 |
| --- | --- |
| Microsoft Teams | Teams의 `워크플로`에서 `채널에 웹후크 경고 보내기`를 골라 팀과 채널을 정하고, 나온 주소를 적습니다. 채팅방으로 받으려면 `채팅에 웹후크 경고 보내기`를 고릅니다. ([Microsoft 도움말](https://support.microsoft.com/ko-kr/office/create-incoming-webhooks-with-workflows-for-microsoft-teams-8ae491c7-0394-4861-ba59-055e33f75498)) 예전의 `수신 웹후크` 커넥터는 Microsoft가 없앴습니다. |
| 텔레그램 | `@BotFather`에서 `/newbot`으로 봇을 만들고 받은 토큰을 적습니다. 알림을 받을 그룹에 봇을 초대하거나 봇에게 아무 말이나 보낸 뒤 `대화방 찾기`를 누르면 대화방이 나옵니다. |
| Slack | [Slack의 앱 화면](https://api.slack.com/apps)에서 앱을 만들고 `Incoming Webhooks`를 켠 뒤 채널을 골라 나온 주소를 적습니다. |
| 다른 프로그램 | `{"event": "alert.started", "payload": {"problems": [...]}}` 형태의 JSON을 POST로 받는 주소를 적습니다. 해결되면 `event`가 `alert.ended`, 맡은 사람이 없어 한 번 더 알릴 때는 `alert.again`, 아침에 다시 알릴 때는 `alert.reminder`, D-aquila 서버가 꺼졌다 켜지면 `alert.away`입니다. 알림 훈련은 `event`가 `drill.started`, `drill.taken`, `drill.ended`이고 `payload`에는 `drill`만 있습니다. 장비 보증은 `event`가 `alert.warranty`이고, `payload`에는 `problems` 대신 `{"warranties": [{"name", "label", "model", "tag", "until", "days"}]}`가 들어 있습니다. |

`알림을 누르면 열릴 주소`에 D-aquila의 주소를 적으면 알림에서 바로 화면을 열 수 있습니다. 장애 한 건을 알리는 메시지에서는 그 장애의 보고서가 열립니다. 텔레그램 토큰은 `generated/d-aquila-config.json`에 저장되며 화면으로는 다시 내보내지 않습니다. 이 파일은 root만 읽을 수 있습니다.

### D-aquila 서버가 꺼졌을 때

꺼진 서버는 스스로 알림을 보낼 수 없습니다. 그래서 세 가지로 알려 드립니다.

- 다시 켜지면 언제부터 언제까지 꺼져 있었는지 바로 알립니다. 처음부터 켜져 있고, `무엇을 알릴까요?`에서 끌 수 있습니다.
- 꺼진 동안에도 알고 싶으면 다른 곳에 있는 감시 서비스가 대신 알리게 합니다. [healthchecks.io](https://healthchecks.io) 같은 인터넷 서비스나 다른 서버에 설치한 Uptime Kuma(`Push` 방식)에서 신호를 받을 주소를 만들어 `신호를 보낼 주소`에 적으세요. D-aquila가 1분마다 그 주소를 열어 살아 있다고 알리고, 신호가 끊기면 그 서비스가 알려 줍니다.
- D-aquila가 두 대 이상이면 서로 지켜보게 합니다. 한쪽의 소식이 5분 동안 없으면 다른 쪽이 알립니다. ([여러 클러스터](#여러-클러스터))

### 보내는 메일

메일 서비스를 고르면 서버 주소와 포트가 저절로 채워집니다. 평소 비밀번호로는 보낼 수 없는 곳이 많습니다.

| 메일 | 미리 할 일 |
| --- | --- |
| Gmail, Google Workspace | 2단계 인증을 켜고 앱 비밀번호를 만듭니다. ([Google 도움말](https://knowledge.workspace.google.com/admin/gmail/send-email-from-a-printer-scanner-or-app)) |
| Microsoft 365 | 회사의 Microsoft 365 관리자가 이 계정의 `Authenticated SMTP`를 켭니다. ([Microsoft 문서](https://learn.microsoft.com/en-us/exchange/mail-flow-best-practices/how-to-set-up-a-multifunction-device-or-application-to-send-email-using-microsoft-365-or-office-365)) 2026년 12월 말부터는 회사 전체에서 비밀번호로 보내기가 기본으로 꺼지며, 관리자가 다시 켤 수 있습니다. ([Microsoft 공지](https://techcommunity.microsoft.com/blog/exchange/updated-exchange-online-smtp-auth-basic-authentication-deprecation-timeline/4489835)) |
| 네이버웍스 | 메일 환경설정에서 외부 앱 비밀번호를 만듭니다. ([네이버웍스 도움말](https://help.worksmobile.com/ko/use-guides/mail/settings/pop3-imap-smtp/)) |
| 다른 메일 서버 | 서버 주소와 포트를 메일 관리자에게 물어 적습니다. 계정이 필요 없는 사내 서버면 계정을 비워 둡니다. |

- 메일에는 색이 있습니다. 빨강은 장애, 초록은 해결, 노랑은 곧 할 일, 파랑은 그 밖의 소식입니다. `알림을 누르면 열릴 주소`를 적어 두면 D-aquila를 여는 버튼도 나옵니다. 글만 보여 주는 메일 프로그램에서는 같은 내용이 글로 나옵니다.
- 포트 587과 25는 연결한 뒤에 TLS를 켜고(STARTTLS), 465는 처음부터 TLS로 연결합니다.
- 메일 서버의 인증서를 확인합니다. 사내 서버가 직접 만든 인증서를 쓰면 `보내는 주소와 암호화`에서 `메일 서버의 인증서 확인`을 끄세요.
- 비밀번호는 `generated/d-aquila-config.json`에 저장되며 이 파일은 root만 읽을 수 있습니다. 화면으로는 다시 내보내지 않습니다.

### 작업 실패 알림

전체 설치에서 작업을 제출할 때 "실패하면 메일로 알려 주기"를 켜면 본인이 적은 주소로 알려 줍니다. 관리자가 메일 서버를 설정해야 쓸 수 있습니다.

- 실패, 제한 시간 초과, 메모리 부족, 노드 장애, 다른 작업에 밀려 중단된 경우에 보냅니다. 성공하거나 취소한 작업은 보내지 않습니다.
- 같은 때 실패한 작업은 한 통으로 묶습니다. 작업 배열은 처음 실패했을 때와 모두 끝났을 때, 많아야 두 통입니다.
- D-aquila에서 제출한 작업만 해당합니다. 터미널의 `sbatch --mail-type`은 전과 같이 Slurm이 처리합니다.

## 여러 클러스터

클러스터마다 있는 D-aquila가 1분에 한 번 짧은 소식을 다른 D-aquila 한 곳(중앙)에 보냅니다. 중앙에서는 모든 클러스터가 괜찮은지 한 화면에서 보고, 어느 D-aquila가 꺼지면 알림을 받습니다. 중앙도 보통의 D-aquila입니다. 서로 지켜보게 할 수도 있습니다. 연결하기 전에는 아무것도 보내지 않고, 클러스터가 하나면 달라지는 것이 없습니다.

두 곳을 연결하는 방법입니다. 둘 다 관리자로 로그인합니다.

1. 중앙의 `관리/설정`에서 `여러 클러스터`를 열고 `클러스터 추가`를 누릅니다.
2. 클러스터의 이름과, 그 클러스터에서 중앙에 연결할 주소(예: `http://192.0.2.10:8000`)를 적습니다. 주소는 대개 미리 적혀 있는 대로 두면 됩니다. 중앙이 스스로 만든 인증서로 암호화했다면 `http://`와 8000 포트가 맞고, 받아 둔 인증서나 프록시를 쓴다면 `https://` 주소가 적혀 있습니다.
3. 나온 연결 코드를 복사합니다. 코드는 한 번만 보이고, 암호처럼 다뤄야 합니다.
4. 그 클러스터의 D-aquila에서 같은 화면을 열어 `중앙에 알리기`에 코드를 붙여 넣고 `연결`을 누릅니다. 되는지 바로 알려 줍니다.
5. 중앙의 메뉴에 `클러스터`가 생깁니다.

`클러스터` 화면의 맨 위에는 확인할 클러스터가 몇 곳인지 한 문장으로 나옵니다. 그 아래에 클러스터마다 지금 있는 장애, 사용률, 하루 또는 일주일의 추이가 나오고, 문제가 있는 곳이 앞에 섭니다. 여덟 곳까지는 카드로, 더 많으면 표로 보여 주며 언제든 바꿀 수 있습니다. `화면 열기`는 그 클러스터의 D-aquila를 새 탭에서 엽니다. 이 버튼은 연결할 때 그 D-aquila를 여는 주소도 적은 클러스터에만 있습니다.

| 묻는 것 | 답 |
| --- | --- |
| 무엇을 보내나요 | 서버의 수와 상태, CPU·GPU·메모리 사용률, 작업의 수, 저장 공간, 전력, 고장 난 디스크와 서버 부품의 수, 지금 있는 장애. 서버와 저장소의 이름은 들어갑니다. 사용자, 작업 이름, 파일, 비밀번호는 보내지 않습니다. 장애에는 Slurm에 적힌 사유와 고장 난 부품의 일련번호가 그대로 들어갑니다. |
| 어느 쪽으로 연결하나요 | 언제나 클러스터에서 중앙으로, 연결할 때 적은 주소로 보냅니다. 보통 중앙의 8000 포트이고, 중앙의 [접속을 암호화](#접속-암호화)해도 그대로 받습니다. 중앙은 클러스터에 접속하지 않으므로 클러스터의 방화벽은 열지 않아도 됩니다. 중앙이 SSH 터널로만 열려 있으면 받을 수 없습니다. |
| 인터넷을 지나가도 되나요 | 소식에는 서명이 있어 아무도 내용을 지어내거나 바꿀 수 없지만, `http://` 주소에서는 중간에서 엿볼 수 있습니다. VPN을 쓰거나, 브라우저가 경고하지 않는 `https://` 주소(받아 둔 인증서나 HTTPS 프록시)로 연결하세요. |
| 소식이 끊기면 | 3분이 지나면 화면의 값이 회색이 되고, 5분이 지나면 알립니다. 모두 한꺼번에 끊기면 중앙의 네트워크부터 확인하라고 알립니다. |
| 그 클러스터의 장애도 중앙에서 알리나요 | `이 클러스터의 장애도 여기서 알리기`를 켜면 그렇습니다. 인터넷에 연결되지 않아 메일을 보낼 수 없는 클러스터에 씁니다. |

- 한 중앙에 클러스터 100개까지, 한 클러스터에서 중앙 5곳까지 연결합니다.
- 코드 하나는 클러스터 하나만 씁니다. 서버를 새로 설치했거나 코드가 새어 나갔으면 `새 코드 만들기`를 누르세요. 이전 코드는 그때부터 쓸 수 없습니다.
- 서버의 시계가 틀려도 됩니다.
- 중앙보다 예전 버전이거나 더 새 버전인 클러스터에는 그 버전이 함께 나옵니다.
- 연결은 `generated/d-aquila-config.json`에, 마지막 소식과 일주일의 추이는 `generated/clusters.sqlite3`에 저장합니다. 두 파일 모두 root만 읽을 수 있습니다.

## 사전 점검

설치 전 또는 문제 발생 시 다음 명령으로 기본 상태를 확인할 수 있습니다.

```bash
bash scripts/preflight.sh
```

확인 항목:

- Slurm client 설치 여부
- Slurm 설정 디렉터리
- Munge socket
- Prometheus 연결 상태

## 로컬 개발

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export D_AQUILA_AUTH_MODE=disabled
uvicorn backend.d_aquila:app --host 0.0.0.0 --port 8000 --reload
```

이렇게 켜면 전체 설치와 같습니다. 관제 전용으로 켜려면 다음과 같이 합니다.

```bash
D_AQUILA_MODE=monitor python -m backend.serve
```

접속 주소:

```text
http://127.0.0.1:8000
```

테스트는 Slurm 없이 실행할 수 있습니다.

```bash
python -m unittest discover tests
```

화면과 서버의 글은 한국어로 적고, 영어는 `english.js`에 모아 둡니다. 화면 스크립트에서는 글을 `t("저장")`이나 `` t`노드 ${count}대` ``처럼 적으세요. 새 글의 영어가 빠지면 `tests/test_language.py`가 어느 글인지 알려 줍니다.

## 운영 주의사항

- 공개 저장소에는 실제 클러스터 노드명, 사용자명, IPMI/BMC 주소, 내부 IP를 커밋하지 마세요.
- 작업 제출과 작업 취소는 실제 Slurm 명령을 실행합니다.
- `D_AQUILA_AUTH_MODE=disabled`는 운영 환경에서 사용하지 마세요.
- 서버의 관리 보드(BMC)는 사용자가 접속할 수 없는 망에 두고, D-aquila에는 읽기만 하는 계정을 적으세요.
- 백업 파일에는 비밀번호가 들어 있습니다. 아무나 읽는 폴더나 메일에 두지 마세요.
- 디스크리스 노드는 재부팅 후 exporter 재배포가 필요할 수 있습니다.
- D-aquila에는 서버의 `/run` 가운데 필요한 폴더만 보입니다. D-aquila를 설치한 뒤에 nslcd, winbind, Lustre를 새로 설치했거나 Slurm이 munge를 쓰지 않게 바꿨다면 `sudo bash scripts/install.sh`를 한 번 더 실행하세요. 그 밖에 로그인에 필요한 폴더가 있으면 앞에 `D_AQUILA_RUN_DIRS=/run/이름`을 붙입니다. Ubuntu에서 munge를 다시 시작하면 D-aquila도 몇 초 안에 스스로 다시 시작해 새로 연결하며, 이때 로그인이 풀립니다.

## 앞으로의 개발 후보

- 작업과 사용자별 자원 사용 효율 표시
- Keycloak 같은 OIDC 로그인, 추가 인증(OTP)
