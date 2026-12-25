// The screen "로그": what happened on the servers, in words that need no knowledge of Linux. /api/logs makes things that
// happened out of the lines of the logs, and the words for them are all here. Loaded before app.js, like racks.js.

const LOG_HOURS = { 1: t("1시간"), 6: t("6시간"), 24: t("24시간"), 168: t("7일") };
const LOG_SPANS = { 1: t("지난 1시간"), 6: t("지난 6시간"), 24: t("지난 24시간"), 168: t("지난 7일") };
// How much something matters: the colour, the icon and the name of the box that counts it.
const LOG_BOXES = {
  now: ["bad", "alarm", t("지금 확인할 일"), t("누군가 지금 살펴봐야 합니다.")],
  watch: ["warn", "eye", t("지켜볼 일"), t("급하지 않거나 이미 해결되었습니다.")],
  know: ["todo", "note", t("알아 둘 일"), t("로그인처럼 늘 있는 일입니다.")]
};
const LOG_TOPICS = {
  security: ["lock", t("로그인·보안")], hardware: ["chip", t("하드웨어")], storage: ["disk", t("저장소")], network: ["plug", t("네트워크")],
  service: ["gear", t("서비스")], system: ["server", t("시스템")], jobs: ["list", t("작업")]
};
const LOG_ICONS = {
  alarm: "M12 7v6M12 16.500v.01M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", check: "M6 12.500l4 4L18.500 8", eye: "M2 12s3.500-7 10-7 10 7 10 7-3.500 7-10 7S2 12 2 12zM9 12a3 3 0 1 0 6 0a3 3 0 1 0-6 0",
  note: "M12 11v6M12 7.500v.01M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", wait: "M12 3a9 9 0 1 0 9 9", away: "M3 3l18 18M10 6.200A10.500 10.500 0 0 1 12 6c6.500 0 10 6 10 6a17 17 0 0 1-3.200 3.800M6.500 7.700A16 16 0 0 0 2 12s3.500 6 10 6a10 10 0 0 0 4.200-.9M10 10a3 3 0 0 0 4 4",
  lock: "M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3", key: "M4 12a4 4 0 1 0 8 0a4 4 0 1 0-8 0M12 12h9M17 12v4M20.500 12v3", person: "M8 8a4 4 0 1 0 8 0a4 4 0 1 0-8 0M4 21c0-4.500 3.500-7 8-7s8 2.500 8 7",
  command: "M3 5h18v14H3zM7 9.500l3 2.500-3 2.500M12.500 15H17", power: "M12 3v8M7 6.200a8 8 0 1 0 10 0", memory: "M3 7h18v9H3zM7 10v3M10.300 10v3M13.700 10v3M17 10v3M6 16v2.500M10 16v2.500M14 16v2.500M18 16v2.500",
  broken: "M3 5h18v14H3zM3 9h18M9.500 11.500l5 5M14.500 11.500l-5 5", glass: "M6 3h12M6 21h12M7.500 3v3.500L12 12l4.500-5.500V3M7.500 21v-3.500L12 12l4.500 5.500V21", clock: "M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M12 7v5l3.500 2",
  disk: "M4 6c0-1.700 3.600-3 8-3s8 1.300 8 3-3.600 3-8 3-8-1.300-8-3zM4 6v12c0 1.700 3.600 3 8 3s8-1.300 8-3V6M4 12c0 1.700 3.600 3 8 3s8-1.300 8-3", stack: "M12 3l9 4.500-9 4.500-9-4.500zM3 12l9 4.500 9-4.500M3 16.500L12 21l9-4.500",
  gear: "M9 12a3 3 0 1 0 6 0a3 3 0 1 0-6 0M12 2.500v4M12 17.500v4M2.500 12h4M17.500 12h4M5.300 5.300l2.800 2.800M15.900 15.900l2.800 2.800M5.300 18.700l2.800-2.800M15.900 8.100l2.800-2.800", again: "M20 11a8 8 0 1 0-2.300 6.500M20 5v6h-6",
  chip: "M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4", card: "M3 6h18v10H3zM7 16v3M11 16v3M9 11a2.500 2.500 0 1 0 5 0a2.500 2.500 0 1 0-5 0", heat: "M10 4.500a2 2 0 0 1 4 0V14a4 4 0 1 1-4 0zM12 9v8",
  file: "M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM9.500 11.500l5 5M14.500 11.500l-5 5", plug: "M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0zM12 17v5", server: "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01",
  list: "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01", words: "M4 4h16v12H10l-5 4v-4H4zM8 8.500h8M8 11.500h5", graph: "M3 3v18h18M7 15l4-5 3 3 5-7", ask: "M9.500 9.500a2.500 2.500 0 1 1 3.700 2.200c-.8.5-1.200 1-1.200 1.900M12 16.700v.01M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", tool: "M14.500 6.500a4 4 0 0 1 5-1l-2.500 2.500 2 2L21.500 7.500a4 4 0 0 1-5.500 4.500L8 20a2.100 2.100 0 0 1-3-3l8-8a4 4 0 0 1 1.500-2.500z"
};
const logIcon = (name) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${LOG_ICONS[name]}"/></svg>`;

// Names that people gave to their servers will be looked up here.
const serverName = (name) => (name ? shownName(name) : name);

// --- what can happen, in words ----------------------------------------------------------------

// Whatever is filled in stands where no Korean particle has to follow it.
const logFrom = (address) => address && t`${address}에서`;
const logAs = (accounts) => accounts && t`계정 ${accounts}`;
const logSpan = (seconds) => formatSpan(Math.abs(seconds)) || t`${Number(Math.abs(seconds).toPrecision(2))}초`;

// A closed row has room for three names, an opened one shows all that came along. The others are counted, servers with a word of their own.
function logNames(names = [], count = names.length, most = names.length, say = (first, more) => t`${first} 외 ${more}개`) {
  const first = names.slice(0, most);
  return first.length && count > first.length ? say(first.join(", "), count - first.length) : first.join(", ");
}
const logNodes = (names = [], count, most) => logNames(names.map(serverName), count, most, (first, more) => t`${first} 외 ${more}대`);

// What the programs of a cluster are for, because their own names say little.
const LOG_SERVICES = [
  [/\.mount$/, t("디스크나 저장소를 폴더에 연결하는 일")],
  [/^slurmctld/, t("Slurm에서 작업을 나눠 주는 프로그램")], [/^slurmd$/, t("이 서버에서 Slurm 작업을 돌리는 프로그램")], [/^slurmdbd/, t("Slurm의 사용 기록을 모으는 프로그램")],
  [/^munge/, t("서버들이 서로를 알아보게 하는 프로그램")], [/^sshd?\b/, t("다른 컴퓨터에서 로그인하게 해 주는 프로그램")], [/^(docker|containerd|podman)/, t("컨테이너를 돌리는 프로그램")],
  [/^(nfs|rpcbind|autofs|lustre|lnet)/, t("여러 서버가 파일을 함께 쓰게 하는 프로그램")], [/^(chrony|ntp|systemd-timesyncd|w32time)/i, t("서버의 시계를 맞추는 프로그램")],
  [/^(firewalld|nftables|iptables|ufw|mpssvc)/i, t("허락하지 않은 접속을 막는 방화벽")], [/^(NetworkManager|systemd-networkd|networking|wicked)/, t("네트워크 연결을 관리하는 프로그램")],
  [/exporter|^(prometheus|grafana|alertmanager)/, t("서버의 상태를 재는 프로그램")], [/^nvidia/, t("GPU를 준비해 두는 프로그램")], [/^(rsyslog|systemd-journald|eventlog)/i, t("서버의 기록을 모으는 프로그램")],
  [/^(cron|atd$)/, t("정해진 시간에 일을 시작하는 프로그램")], [/^(sssd|nslcd|slapd|winbind)/, t("계정을 확인하는 프로그램")], [/^(mariadb|mysql|postgresql)/, t("자료를 저장하는 데이터베이스")],
  [/^(httpd|nginx|apache2)/, t("웹 화면을 내보내는 프로그램")], [/^(smartd|smartmontools|mdmonitor|zfs)/, t("디스크의 건강을 살피는 프로그램")]
];
const LOG_REASONS = {
  exit: t("이번에는 스스로 오류를 내고 끝났습니다."), time: t("이번에는 정해진 시간 안에 답하지 않아 중단되었습니다."), memory: t("이번에는 메모리가 부족해 종료되었습니다."),
  signal: t("이번에는 사람이나 다른 프로그램이 강제로 끝냈습니다."), crash: t("이번에는 잘못된 동작으로 꺼졌습니다.")
};
const LOG_DISKS = { read: t("읽지 못한 곳이 있음"), write: t("쓰지 못한 곳이 있음"), smart: t("디스크가 스스로 이상을 알림"), timeout: t("제때 답하지 않음"), missing: t("켜질 때 찾지 못함") };
// systemd writes the folder /data/lab as data-lab.mount.
const mountedAt = (service = "") => (/\.mount$/.test(service) ? `/${service.slice(0, -6).replace(/-/g, "/").replace(/\\x([0-9a-f]{2})/gi, (_, code) => String.fromCharCode(parseInt(code, 16)))}`.replace(/^\/+/, "/") : "");
const aboutService = ({ service, name }) => wordFor(LOG_SERVICES, service) || (name !== service && name);

const MAKE_ROOM = t("오래된 큰 파일을 다른 곳으로 옮겨 공간을 만드세요. 지우기 전에는 파일 주인에게 먼저 물어보세요.");
const COOL_DOWN = t("팬이 도는지, 먼지나 물건이 바람길을 막지 않는지, 전산실이 덥지 않은지 확인하세요.");
const WAKE_NODE = t("서버의 전원과 네트워크를 확인하세요. 서버가 켜져 있으면 그 서버에서 slurmd 서비스가 돌고 있는지 확인하세요.");
const STORAGE_GONE = t("여러 서버가 함께 쓰는 저장소와 연결이 끊겼습니다. 다시 연결될 때까지 그곳의 파일을 쓰는 작업은 멈춰서 기다립니다.");
const BRING_STORAGE = t("저장소 서버가 켜져 있는지, 네트워크가 연결되어 있는지 확인하세요. 저장소가 돌아오면 작업은 대개 이어서 돌아가니 급하게 취소하지 마세요.");
const AFTER_START = t("그 뒤에 서버를 다시 켰으니 지금 할 일은 없습니다. 되풀이되면 서버를 관리하는 사람에게 아래 로그 원문을 보여 주세요.");
const DISK_WEAK = t("디스크가 곧 고장 날 수 있다는 신호입니다. 고장 나면 그 디스크의 파일을 읽지 못하게 됩니다.");
const CHANGE_DISK = t("먼저 중요한 파일을 다른 곳에 복사해 두세요. 그다음 디스크를 점검하고 교체하세요. 여러 디스크를 묶어 쓰는 서버(RAID)라면 나머지 디스크가 정상인지 확인한 뒤에 교체하세요.");

// What D-aquila finds itself has a title of the server (alerts.Problem). The first pattern that fits explains it, and tests/test_log_page.py knows
// which one has to fit.
const LOG_PROBLEMS = [
  // Told by another cluster: its name stands before the dot, and what is wrong there behind it.
  [/^.+ · /, { icon: "server", means: t("연결된 다른 클러스터에서 생긴 일을 그곳의 D-aquila가 알려 왔습니다."), advice: t("클러스터 화면에서 그 클러스터를 찾아 그곳의 D-aquila를 열고, 거기서 자세한 내용을 확인하세요.") }],
  [/소식 끊김$/, {
    icon: "away",
    means: t("연결된 다른 클러스터의 D-aquila가 5분 넘게 소식을 보내지 않았습니다. 그곳의 서버가 꺼졌거나 네트워크가 끊겼을 때 생깁니다. 그동안 그 클러스터에 장애가 나도 여기서는 알 수 없습니다."),
    advice: t("그 클러스터의 D-aquila 화면이 열리는지 먼저 확인하세요. 열리지 않으면 그곳의 담당자에게 서버와 네트워크를 확인해 달라고 하세요."),
    later: t("지금은 다시 소식이 옵니다. 끊겨 있던 동안에 생긴 일은 그곳의 D-aquila에서 확인하세요.")
  }],
  [/Slurm에서만 꺼짐$/, { icon: "power", means: t("서버는 켜져 있는데 Slurm이 이 서버를 쓸 수 없다고 알렸습니다. 서버를 다시 켠 뒤나 그 서버의 slurmd 서비스가 멈췄을 때 많이 생기고, 그동안 그곳에서는 작업이 돌지 않습니다."), advice: t("그 서버에서 slurmd 서비스가 돌고 있는지 확인하세요. 돌고 있는데도 그대로이면 Slurm을 관리하는 사람에게 이 서버를 다시 쓰게 해 달라고 하세요.") }],
  [/꺼짐$/, { icon: "power", means: t("Slurm이 이 서버를 쓸 수 없다고 알렸습니다. 서버가 꺼졌거나 네트워크가 끊겼을 때 가장 많이 생기고, 그동안 그곳에서는 작업이 돌지 않습니다."), advice: WAKE_NODE }],
  [/점검 상태$/, { icon: "tool", means: t("이 서버는 새 작업을 받지 않고 쉬고 있습니다. 관리자가 점검하려고 쉬게 했거나, Slurm이 문제를 찾아 스스로 뺐을 때 생깁니다."), advice: t("일부러 쉬게 했다면 할 일이 없습니다. 아니라면 사유에 적힌 문제를 고친 뒤 다시 작업을 받게 하세요.") }],
  [/^Slurm 응답 없음/, { icon: "list", means: t("작업을 나눠 주는 Slurm이 답하지 않아 새 작업을 받을 수 없습니다. 이미 돌고 있는 작업은 대개 계속됩니다."), advice: t("Slurm을 관리하는 서버가 켜져 있는지, 그 서버에서 slurmctld 서비스가 돌고 있는지 확인하세요.") }],
  [/ GPU \d+°C/, { icon: "heat", means: t("GPU가 너무 뜨거우면 스스로 속도를 낮추고, 오래가면 고장 날 수 있습니다."), advice: COOL_DOWN }],
  [/번 GPU (메모리 )?고장$/, { icon: "card", means: t("GPU 카드가 고장을 알렸습니다. 그 GPU를 쓰는 작업은 실패할 수 있고, 다른 GPU는 계속 쓸 수 있습니다."), advice: t("그 서버에 작업이 더 들어가지 않게 하고, 돌고 있는 작업이 끝나면 서버를 다시 켜 보세요. 그대로이면 서버 제조사에 오류 번호를 알려 주고 교체를 문의하세요.") }],
  [/번 GPU 이상 징후$/, { icon: "card", means: t("GPU 카드가 평소와 다른 일을 알렸습니다. 아직 쓸 수 있지만, 되풀이되면 고장의 신호일 수 있습니다."), advice: t("급하지 않습니다. 작업이 없을 때 서버를 한 번 다시 켜고, 같은 알림이 또 오면 서버 제조사에 문의하세요.") }],
  [/ GPU \d+장 중 \d+장만 보임$/, { icon: "card", means: t("전에 있던 GPU 가운데 일부를 서버가 찾지 못합니다. GPU가 고장 났거나, 자리에서 빠졌거나, 전기가 들어가지 않을 때 생깁니다."), advice: t("작업이 끝나면 서버를 끄고 전원을 뺐다가 다시 켜 보세요. 그래도 보이지 않으면 서버 제조사에 점검을 문의하세요. 일부러 뺐다면 할 일이 없습니다.") }],
  [/ GPU가 하나도 보이지 않음$/, { icon: "card", means: t("GPU를 재는 프로그램이 GPU를 하나도 찾지 못합니다. GPU보다 드라이버에 문제가 있거나, 서버가 켜질 때 그 프로그램이 드라이버보다 먼저 시작했을 때 많이 생깁니다."), advice: t("그 서버에서 GPU 드라이버의 명령(NVIDIA는 nvidia-smi)을 실행해 보세요. GPU가 나오면 GPU를 재는 프로그램만 다시 시작하고, 나오지 않으면 드라이버를 확인하세요.") }],
  [/^서버실이 너무 더움/, { icon: "heat", means: t("여러 서버로 들어가는 공기가 함께 뜨거워졌습니다. 에어컨이 멈췄을 때 가장 많이 생기고, 그대로 두면 서버들이 스스로 느려지거나 꺼집니다."), advice: t("에어컨이 돌고 있는지 바로 확인하세요. 오래 걸리면 급하지 않은 서버부터 꺼서 열을 줄이세요.") }],
  // A single cable, of InfiniBand or of any other network.
  [/ (InfiniBand|네트워크) 연결 끊김 \(/, { icon: "plug", means: t("전에 연결되어 있던 네트워크 선에서 신호가 사라졌습니다. 선이 빠졌거나, 상했거나, 맞은편 스위치가 꺼졌을 때 생깁니다. 여러 서버를 함께 쓰는 작업은 느려지거나 멈출 수 있습니다."), advice: t("선이 양쪽에 잘 꽂혀 있는지, 스위치가 켜져 있는지 확인하세요. 여러 서버에서 함께 끊겼으면 스위치부터 보세요. 일부러 뺐다면 할 일이 없습니다.") }],
  [/ 연결이 느려짐 \(/, { icon: "plug", means: t("네트워크 선이 전보다 낮은 속도로 연결되어 있습니다. 선이나 꽂는 부품이 상했을 때 많이 생깁니다. 작업은 계속되지만 파일을 주고받는 일이 느려집니다."), advice: t("선을 다시 꽂아 보고, 그래도 되풀이되면 선이나 꽂는 부품을 바꿔 보세요.") }],
  [/ 시계가 .+ (빠름|느림)$/, { icon: "clock", means: t("서버마다 시계가 다르면 로그인이나 작업 제출이 안 되고, 파일의 시간이 어긋날 수 있습니다."), advice: t("시간을 알려 주는 서버(NTP)에 연결되는지 확인하세요. 대개 저절로 맞춰지지만, 계속 보이면 시간 설정을 고쳐야 합니다.") }],
  [/^Slurm 기록 서비스/, { icon: "list", means: t("끝난 작업과 사용량을 적어 두는 Slurm의 서비스가 답하지 않습니다. 작업은 계속 돌아가지만, 지난 작업과 사용량을 볼 수 없습니다."), advice: t("Slurm을 관리하는 서버에서 slurmdbd 서비스와 그 데이터베이스(MariaDB나 MySQL)가 돌고 있는지 확인하세요."), later: t("지금은 다시 답합니다. Slurm이 그동안의 기록을 모아 두었다가 대개 저절로 채워 넣습니다.") }],
  [/파일 수 \d+% 사용$|파일 수가 거의 남지 않음/, { icon: "disk", means: t("저장소에 둘 수 있는 파일의 개수에도 한도가 있습니다. 한도에 닿으면 공간이 남아 있어도 새 파일을 만들지 못합니다."), advice: t("작은 파일이 아주 많은 폴더를 찾아 하나로 묶거나 정리하세요. 지우기 전에는 파일 주인에게 먼저 물어보세요.") }],
  [/\d+% 사용$|저장 공간이 거의 남지 않음/, { icon: "disk", means: t("공간이 모두 차면 새 파일을 저장하지 못해 프로그램이 멈추거나 작업 결과가 없어질 수 있습니다."), advice: MAKE_ROOM }],
  [/디스크 고장$/, { icon: "disk", means: t("디스크 하나가 고장 났습니다. 여러 디스크를 묶어 쓰는 장비(RAID)라면 나머지 디스크로 계속 쓸 수 있지만, 더 고장 나면 파일을 잃을 수 있습니다."), advice: CHANGE_DISK }],
  [/디스크 \d+개에 한꺼번에 문제가 생김$/, { icon: "disk", means: t("한 상자나 한 서버의 디스크 여럿이 같은 때에 보이지 않거나 말을 듣지 않게 됐습니다. 디스크가 한꺼번에 고장 나는 일은 드물고, 대개 케이블이 빠졌거나 연결 모듈이나 전원에 문제가 있습니다."), advice: t("디스크를 빼지 말고, 상자의 전원과 서버로 가는 케이블, 연결 모듈부터 확인하세요. 다시 연결되면 ZFS나 RAID가 정상으로 돌아왔는지도 확인하세요.") }],
  [/디스크 \d+개가 한꺼번에 빠짐$/, { icon: "disk", means: t("아무 데도 쓰지 않던 디스크 여럿이 같은 때에 보이지 않게 됐습니다. 사람이 뺐을 때 가장 많이 생깁니다."), advice: t("일부러 뺐다면 할 일이 없고, 하루가 지나면 저절로 해결로 바뀝니다. 아니면 케이블과 전원을 확인하세요.") }],
  [/디스크 묶음에서 디스크가 빠져 있음: /, { icon: "disk", means: t("여러 디스크를 묶어 쓰는 RAID나 ZFS에 있어야 할 디스크가 하나 이상 없습니다. D-aquila가 살피기 전부터 없었거나 서버가 다시 시작하면서 잊어서, 어느 칸인지는 알 수 없습니다. 하나가 더 고장 나면 파일을 잃을 수 있습니다."), advice: t("그 서버에서 zpool status, cat /proc/mdstat이나 RAID 컨트롤러의 프로그램으로 무엇이 없는지 확인하세요. 새 디스크를 넣고 묶음에 더하면 복구가 시작됩니다.") }],
  [/디스크 이상 징후$/, { icon: "disk", means: DISK_WEAK, advice: CHANGE_DISK }],
  // For some reasons LOG_PARTS has better words.
  [/부품 고장: /, {
    icon: "chip",
    means: t("서버 안에서 부품을 살피는 관리 보드(BMC)가 고장이라고 알렸습니다. 팬이나 전원 장치라면 나머지로 버티고 있을 수 있지만, 그대로 두면 서버가 느려지거나 꺼질 수 있습니다."),
    advice: t("하드웨어 화면의 부품 상태에서 어떤 부품인지 확인하고, 서버 제조사에 점검이나 교체를 문의하세요.")
  }],
  [/부품 이상 징후: /, {
    icon: "chip",
    means: t("서버 안에서 부품을 살피는 관리 보드(BMC)가 이 부품이 평소와 다르다고 알렸습니다. 아직 돌아가더라도 고장의 신호일 수 있습니다."),
    advice: t("하드웨어 화면의 부품 상태에서 까닭을 확인하세요. 선을 꽂는 부품이면 선이 빠지지 않았는지 먼저 보고, 그대로이면 서버 제조사에 점검을 문의하세요.")
  }],
  [/저장소 (서버 )?응답 없음$/, { icon: "stack", means: STORAGE_GONE, advice: BRING_STORAGE }],
  [/서버 응답 없음$/, {
    icon: "power",
    means: t("이 서버의 측정 프로그램도 서버 자신도 답하지 않습니다. 서버가 꺼졌거나 네트워크가 끊겼을 때 생기고, 그동안 그 서버가 하던 일은 멈춥니다."),
    advice: t("서버의 전원이 들어와 있는지, 네트워크 케이블이 빠지지 않았는지 확인하세요. 켜져 있으면 모니터를 연결해 화면에 무엇이 나오는지 보세요."),
    later: t("지금은 다시 답합니다. 일부러 껐다 켠 것이 아니라면 그때 이 서버의 로그에서 까닭을 확인하세요.")
  }],
  [/연결 안 됨$/, {
    icon: "stack",
    means: t("이 서버가 켜질 때마다 연결하던 디스크나 저장소가 지금은 빠져 있습니다. 서버를 다시 켰을 때 저장소 서버가 아직 꺼져 있었거나, 디스크가 고장 났을 때 생깁니다. 폴더는 비어 보이고, 지금 그 폴더에 저장하는 파일은 이 서버의 시스템 디스크에 쌓입니다."),
    advice: t("디스크나 저장소 서버가 켜져 있는지 확인하고, 서버를 관리하는 사람에게 그 폴더를 다시 연결(마운트)해 달라고 하세요. 그때까지는 그 폴더를 쓰는 작업을 시작하지 마세요."),
    later: t("지금은 다시 연결되어 있습니다. 빠져 있던 동안 그 폴더에 저장한 파일은 거기에 없을 수 있으니, 그때 돌던 작업의 결과를 확인하세요.")
  }],
  [/읽기 전용으로 바뀜$/, {
    icon: "disk",
    means: t("디스크에 오류가 생기면 서버는 파일이 더 망가지지 않게 스스로 쓰기를 막습니다. 파일을 읽을 수는 있지만 새로 저장할 수 없어서, 이 서버에서 도는 작업은 대부분 실패합니다."),
    advice: t("이 서버에 새 작업을 보내지 말고, 중요한 파일부터 다른 곳에 복사하세요. 그다음 디스크 상태를 확인하고, 고장이면 디스크를 바꾸세요."),
    later: t("지금은 다시 쓸 수 있습니다. 서버를 다시 켜면 풀리지만 원인이 사라졌다는 뜻은 아니니, 디스크 상태를 확인하세요.")
  }],
  // Nothing waits here: reading fails at once, and writing succeeds on the wrong disk.
  [/연결 끊김$/, {
    icon: "stack",
    means: t("여러 서버가 함께 쓰는 저장소가 이 서버에서는 빠져 있습니다. 그곳의 파일이 보이지 않고, 지금 그 폴더에 저장하는 파일은 저장소가 아니라 이 서버의 디스크에 쌓일 수 있습니다."),
    advice: t("저장소가 돌아올 때까지 그 폴더를 쓰는 작업은 시작하지 마세요. 저장소 서버가 켜져 있는지 확인하고, 서버를 관리하는 사람에게 저장소를 다시 연결(마운트)해 달라고 하세요."),
    later: t("지금은 다시 연결되어 있습니다. 빠져 있던 동안 그 폴더에 저장한 파일은 저장소에 없을 수 있으니, 그때 돌던 작업의 결과를 확인하세요.")
  }],
  [/수집 중단$|^Prometheus 응답 없음/, { icon: "graph", means: t("서버의 상태를 재고 모으는 프로그램이 답하지 않아 그래프가 비어 있습니다. 서버가 꺼졌거나 그 프로그램이 멈췄을 때 생깁니다."), advice: t("서버가 켜져 있는지 먼저 확인하세요. 켜져 있으면 '관리/설정'의 '연결'에서 어떤 프로그램이 답하지 않는지 볼 수 있습니다.") }],
  [/^D-aquila가 기록을 남기지 못함$/, {
    icon: "disk",
    means: t("D-aquila가 자기 폴더에 아무것도 쓰지 못하고 있습니다. 저장 공간이 가득 찼거나 디스크가 고장 났을 때 생깁니다. 지금 화면과 알림은 계속 되지만, 그동안의 그래프와 리포트 자료는 남지 않습니다."),
    advice: t("D-aquila가 설치된 서버에서 저장 공간을 비우세요. 공간이 남아 있다면 디스크가 고장 난 것일 수 있으니 서버를 관리하는 사람에게 알리세요."),
    later: t("지금은 다시 기록하고 있습니다. 그동안의 그래프는 비어 있을 수 있습니다.")
  }],
  [/^D-aquila가 확인하지 못함: /, {
    icon: "away",
    means: t("D-aquila가 이것을 15분 넘게 새로 확인하지 못했습니다. 물어봐도 답이 오지 않는 것이라, 화면에는 마지막으로 본 모습이나 '확인 안 됨'이 나옵니다. 그동안 여기에 고장이 나도 알림이 오지 않습니다."),
    advice: t("다른 화면이 잘 나오면 급하지 않습니다. 바로 위에 적힌 것부터 확인하고, 그래도 그대로이면 D-aquila를 다시 켜 보세요."),
    later: t("지금은 다시 확인하고 있습니다. 그동안 생긴 문제가 남아 있으면 그 뒤에 알림이 나갔습니다.")
  }],
  [/^D-aquila 설정이 사라짐$/, {
    icon: "tool",
    means: t("D-aquila의 설정 파일이 깨졌고 사본도 없어서, 새로 설치한 것처럼 켜졌습니다. 알림 받을 곳, 보증 날짜, 랙 배치가 비어 있습니다."),
    advice: t("관리/설정에서 알림 받을 곳부터 다시 적으세요. 깨진 파일은 남겨 두었으니, 설치한 사람이 필요한 내용을 꺼내 볼 수 있습니다.")
  }],
  [/^D-aquila 설정을 사본으로 되살림$/, {
    icon: "tool",
    means: t("D-aquila의 설정 파일이 깨져 있어, 마지막으로 저장할 때 남겨 둔 사본으로 켰습니다. 서버의 전기가 갑자기 나갔거나 파일을 손으로 고쳤을 때 생깁니다."),
    advice: t("관리/설정에서 알림 받을 곳과 보증 날짜가 맞는지 한 번 확인하세요. 맞으면 할 일이 없습니다."),
    later: t("설정을 확인했다면 할 일이 없습니다.")
  }],
  [/^D-aquila 자료의 사본을 만들지 못함$/, {
    icon: "disk",
    means: t("D-aquila는 설정과 기록의 사본을 매일 밤 만드는데, 어젯밤에는 만들지 못했습니다. 사본은 서버가 고장 났을 때 그대로 되살리는 데 쓰입니다. 화면과 알림은 전처럼 됩니다."),
    advice: t("관리/설정의 백업에 까닭이 있습니다. 대개는 D-aquila가 설치된 서버의 저장 공간이 모자란 것이니, 공간을 비우면 한 시간 안에 저절로 만듭니다.")
  }],
  [/^(월간 )?리포트 메일이 나가지 않음$/, {
    icon: "again",
    means: t("정한 때에 보내는 리포트 메일을 하루가 넘도록 보내지 못했습니다. 메일 계정의 비밀번호가 바뀌었거나 메일 서버에 연결되지 않을 때 생깁니다."),
    advice: t("관리/설정의 장애 알림에서 메일 설정을 확인한 뒤, 리포트 화면의 '표지와 메일'에서 한 통 보내 보세요. 잘 나가면 이 알림도 끝납니다.")
  }],
  [/ 알림이 나가지 않습니다$/, {
    icon: "alarm",
    means: t("장애 알림을 보내는 길 하나가 30분 넘게 막혀 있습니다. 그동안 그 길로만 알림을 받는 사람은 장애가 나도 모릅니다."),
    advice: t("이유는 바로 위에 있습니다. 고친 뒤 '관리/설정'의 '장애 알림'에서 시험 알림을 보내 보세요."),
    later: t("지금은 다시 나갑니다. 막혀 있던 동안 알리지 못한 장애 가운데 남아 있는 것은 그 뒤에 보냈습니다.")
  }],
  [/^D-aquila 접속이 암호화되지 않음$/, {
    icon: "key",
    means: t("접속을 암호화하도록 설치했는데 켜지 못해, D-aquila가 암호화 없이 켜졌습니다. 로그인할 때 쓰는 서버의 비밀번호를 지나가는 길에서 읽을 수 있습니다."),
    advice: t("관리/설정의 접속 암호화에 이유가 나옵니다. 고친 뒤 D-aquila를 다시 켜세요."),
    later: t("지금은 다시 암호화됩니다. 그동안 로그인한 사람이 있으면 비밀번호를 바꾸는 것이 안전합니다.")
  }],
  [/^D-aquila 인증서가 (곧 )?끝남$/, {
    icon: "key",
    means: t("접속을 암호화하는 인증서에는 끝나는 날이 있습니다. 끝나면 브라우저가 위험하다고 경고하고 화면을 열지 않을 수 있습니다."),
    advice: t("새 인증서를 받아 지금 쓰는 파일과 같은 곳에 두세요. 10분 안에 바꿔 씁니다. D-aquila가 스스로 만든 인증서라면 저장 공간이 가득 차지 않았는지 확인하세요."),
    later: t("새 인증서로 바뀌었습니다.")
  }],
  // These two are over when D-aquila can tell them.
  [/^D-aquila 서버가 꺼졌다/, { icon: "power", means: t("D-aquila가 설치된 서버가 꺼졌다가 다시 켜졌습니다. 꺼져 있던 동안에는 다른 서버들을 살피지 못했고, 알림도 보내지 못했습니다."), later: t("일부러 껐다면 할 일이 없습니다. 아니라면 이 서버의 전원을 확인하고, 그동안 다른 서버에 문제가 없었는지 살펴보세요.") }],
  [/^D-aquila가 멈췄다가/, { icon: "again", means: t("서버는 켜져 있었지만 D-aquila가 멈춰 있었습니다. 그동안에는 서버들을 살피지 못했고, 알림도 보내지 못했습니다."), later: t("D-aquila를 업데이트했거나 일부러 멈췄다면 할 일이 없습니다. 아니라면 D-aquila를 설치한 사람에게 알려 주세요.") }]
];
// The title about a part has only its name. What to do hangs on the reason, which stands at the start of the detail (see parts.py): nobody needs a new
// power supply because a cable fell out.
const LOG_PARTS = [
  [/ · 전원이 들어오지 않음/, {
    icon: "plug",
    means: t("서버의 전원 장치 하나에 전기가 들어오지 않았습니다. 이럴 때는 다른 전원 장치만으로 버티고, 그것마저 멈추면 서버가 꺼집니다."),
    advice: t("전원선이 빠지지 않았는지, 선이 꽂힌 콘센트에 전기가 들어오는지 확인하세요. 모두 괜찮으면 서버 제조사에 교체를 문의하세요.")
  }],
  [/ · 서버 덮개가 열림/, {
    icon: "server",
    means: t("서버의 덮개가 열려 있거나, 열렸던 적이 있습니다. 덮개가 열려 있으면 바람이 새어 부품이 뜨거워집니다."),
    advice: t("덮개를 끝까지 닫으세요. 닫혀 있는데도 그대로이면 관리 보드(BMC)에서 이 표시를 지우세요. 아무도 연 적이 없다면 누가 서버를 만졌는지 알아보세요.")
  }],
  [/ · 예비 없이 돌아가는 중/, {
    icon: "power",
    means: t("팬이나 전원 장치가 하나 모자라 여유가 없어졌습니다. 이대로도 돌아가지만, 하나가 더 멈추면 서버가 꺼질 수 있습니다."),
    advice: t("하드웨어 화면의 부품 상태에서 멈춘 팬이나 전기가 들어오지 않는 전원 장치가 있는지 확인하세요.")
  }],
  // By the name of the part, or by the limit that it passed.
  [/(고장|징후): [^·]*(temp|ambient|inlet|exhaust)| · 기준 \S+°C/i, {
    icon: "heat",
    means: t("서버 안의 온도가 정해진 기준을 벗어났습니다. 너무 뜨거우면 서버가 스스로 느려지거나 꺼질 수 있습니다."),
    advice: COOL_DOWN
  }]
];
const aboutPart = ({ title, detail }) => /부품 (고장|이상 징후): /.test(title) && wordFor(LOG_PARTS, `${title} · ${detail}`);
const aboutProblem = (facts) => aboutPart(facts) || wordFor(LOG_PROBLEMS, facts.title)
  || { icon: "alarm", means: t("D-aquila가 서버들을 살피다가 직접 찾은 문제입니다."), advice: t("제목에 적힌 서버나 저장소부터 확인하세요.") };

// By the number of the error (Xid), as NVIDIA explains it.
const LOG_GPU = {
  48: t("GPU의 메모리에서 고치지 못한 오류가 났습니다. 그때 그 GPU를 쓰던 작업은 실패했을 수 있습니다."),
  63: t("GPU가 메모리의 약한 부분을 찾아 예비 부분으로 바꾸기로 했습니다. 다음에 서버를 켤 때 바뀝니다."),
  64: t("GPU가 메모리의 약한 부분을 예비 부분으로 바꾸려고 했지만 하지 못했습니다. 메모리가 고장 나고 있을 수 있습니다."),
  74: t("GPU끼리 이어 주는 연결(NVLink)에서 오류가 났습니다. 여러 GPU를 함께 쓰는 작업이 실패할 수 있습니다."),
  79: t("서버가 GPU를 더 이상 찾지 못합니다. 서버를 다시 켤 때까지 그 GPU를 쓸 수 없습니다."),
  94: t("GPU의 메모리에서 오류가 났지만, 그 부분을 쓰던 프로그램만 멈추고 끝났습니다."),
  119: t("GPU 안에서 GPU를 관리하는 프로그램이 답하지 않습니다. 그 GPU가 멈춘 것처럼 보일 수 있습니다."),
  154: t("GPU가 다시 시작해야 제대로 쓸 수 있다고 알렸습니다. 대개 같은 때에 다른 오류가 먼저 있었습니다.")
};
// What the drivers say in words, without such a number.
const LOG_GPU_WORDS = {
  memory: LOG_GPU[48], switch: t("서버 안에서 GPU끼리 자료를 주고받게 하는 장치(NVSwitch)가 오류를 알렸습니다. 여러 GPU를 함께 쓰는 작업이 실패할 수 있습니다."),
  hang: t("GPU가 맡은 일을 제때 끝내지 못해 드라이버가 멈춘 것으로 보았습니다. 그때 그 GPU를 쓰던 작업은 실패했을 수 있습니다.")
};
const GPU_ALIKE = { 95: 48, 140: 48, 120: 119 };

// Why Slurm gives a node no work: in short, what it means, what to do.
const LOG_NODE_OUT = {
  memory: [t("메모리가 설정보다 적음"), t("서버에 있는 메모리가 Slurm의 설정에 적힌 것보다 적어 새 작업을 보내지 않습니다. 메모리 부품이 빠졌거나 고장 났을 때, 또는 설정이 틀렸을 때 생깁니다."),
    t("서버를 관리하는 사람에게 메모리가 모두 보이는지 확인해 달라고 하세요. 모두 있다면 slurm.conf의 RealMemory를 실제 크기에 맞게 줄이면 됩니다.")],
  gpu: [t("GPU가 설정보다 적음"), t("서버에서 찾은 GPU가 Slurm의 설정에 적힌 것보다 적어 새 작업을 보내지 않습니다. GPU가 고장 났거나 자리에서 빠졌을 때 많이 생깁니다."),
    t("그 서버에서 nvidia-smi 같은 명령에 GPU가 모두 나오는지 확인하세요. 모자라면 서버를 껐다 켜 보고, 그래도 보이지 않으면 서버 제조사에 문의하세요.")],
  cpu: [t("CPU가 설정보다 적음"), t("서버에 있는 CPU가 Slurm의 설정에 적힌 것보다 적어 새 작업을 보내지 않습니다. 서버의 CPU 설정을 바꿨거나 Slurm의 설정이 틀렸을 때 생깁니다."),
    t("그 서버에서 slurmd -C를 실행해 나온 값과 slurm.conf에 적힌 값을 맞추세요.")],
  stuck: [t("작업이 끝나지 않고 남음"), t("작업을 끝내라고 했는데도 프로그램이 남아 있어, 다음 작업에 방해가 되지 않게 새 작업을 보내지 않습니다. 저장소가 답하지 않을 때 가장 많이 생깁니다."),
    t("저장소가 제대로 답하는지 먼저 확인하세요. 남은 프로그램이 사라지지 않으면 서버를 다시 켜고, Slurm을 관리하는 사람에게 이 노드를 다시 쓰게 해 달라고 하세요.")],
  prolog: [t("작업 전 준비가 실패함"), t("작업을 시작하기 전에 도는 준비 프로그램(Prolog)이 실패해 새 작업을 보내지 않습니다. 작업이 잘못된 것이 아니라 서버의 준비가 잘못된 것입니다."),
    t("Slurm을 관리하는 사람에게 그 서버에서 준비 프로그램이 왜 실패하는지 확인하고, 고친 뒤 이 노드를 다시 쓰게 해 달라고 하세요.")],
  epilog: [t("작업 뒤 정리가 실패함"), t("작업이 끝난 뒤에 도는 정리 프로그램(Epilog)이 실패해 새 작업을 보내지 않습니다. 끝난 작업의 결과에는 대개 영향이 없습니다."),
    t("Slurm을 관리하는 사람에게 그 서버에서 정리 프로그램이 왜 실패하는지 확인하고, 고친 뒤 이 노드를 다시 쓰게 해 달라고 하세요.")]
};

// For every kind: icon, title, note (what stands below the title: names and numbers), means and advice. Each is a text, or
// makes one out of the facts of what happened. "later" is the advice for what ended by itself.
const LOG_KINDS = {
  login_refused: {
    icon: "lock",
    title: (_, { level }) => (level === "info" ? t("로그인이 거절되었습니다") : t("로그인 시도가 여러 번 거절되었습니다")),
    note: ({ from, users, user_count }) => [logFrom(from), logAs(logNames(users, user_count, 3))],
    means: (_, { level }) => (level === "info"
      ? t("계정이나 비밀번호가 맞지 않아 서버가 막았습니다. 비밀번호를 잘못 입력했을 때 흔히 생깁니다.")
      : t("계정이나 비밀번호가 맞지 않아 서버가 모두 막았습니다. 비밀번호를 아무거나 넣어 보는 프로그램 때문에, 인터넷에 열린 서버에서는 흔한 일입니다.")),
    advice: (_, { level }) => (level === "info"
      ? t("몇 번뿐이면 할 일이 없습니다. 같은 주소에서 계속되면 누구인지 확인하세요.")
      : t("아는 사람의 주소인지 확인하세요. 모르는 주소이면 방화벽에서 막고, 쉬운 비밀번호를 쓰는 계정이 없는지 살펴보세요."))
  },
  login_guessed: {
    icon: "key",
    title: t("비밀번호가 뚫렸을 수 있습니다"),
    note: ({ from, user }) => [logFrom(from), logAs(user)],
    means: ({ failures }) => [
      failures ? t`같은 주소에서 ${failures}번 틀린 뒤에 로그인에 성공했습니다.` : t("같은 주소에서 여러 번 틀린 뒤에 로그인에 성공했습니다."),
      t("비밀번호를 계속 넣어 보던 누군가가 알아냈을 수도 있고, 계정 주인이 여러 번 잘못 입력했을 수도 있습니다.")
    ],
    advice: t("먼저 계정 주인에게 본인이 로그인했는지 물어보세요. 아니라면 바로 그 계정의 비밀번호를 바꾸고, 열려 있는 접속을 끊고, 보안 담당자에게 알리세요.")
  },
  login: {
    icon: "person",
    title: ({ user }) => (user ? t`${user} 계정으로 로그인했습니다` : t("서버에 로그인했습니다")),
    note: ({ from, how }) => [logFrom(from), { key: t("SSH 키로"), password: t("비밀번호로"), kerberos: t("중앙 인증(Kerberos)으로"), host: t("서로 믿게 해 둔 서버에서") }[how]],
    means: t("이 계정으로 서버에 제대로 로그인했습니다. 늘 있는 일입니다."),
    advice: t("아는 계정과 주소이면 할 일이 없습니다. 처음 보는 주소이면 계정 주인에게 본인인지 물어보세요.")
  },
  admin_command: {
    icon: "command",
    title: ({ user, as }) => (!user ? t("관리자 명령을 실행했습니다") : (as || "root") === "root" ? t`${user} 계정으로 관리자 명령을 실행했습니다` : t`${user} 계정이 ${as} 계정으로 명령을 실행했습니다`),
    note: ({ command }) => [command],
    means: ({ as }) => ((as || "root") === "root"
      ? t("서버의 모든 것을 바꿀 수 있는 관리자 권한(root)으로 명령을 실행했다는 기록입니다. 서버를 관리할 때 늘 생깁니다.")
      : t("다른 계정의 권한으로 명령을 실행했다는 기록입니다. 서버를 관리할 때 늘 생깁니다.")),
    advice: t("누가 왜 했는지 아는 일이면 할 일이 없습니다. 모르는 일이면 그 사람에게 무엇을 했는지 물어보세요.")
  },
  admin_refused: {
    icon: "lock",
    title: ({ user }) => (user ? t`${user} 계정의 관리자 명령이 거절되었습니다` : t("관리자 명령이 거절되었습니다")),
    note: ({ why }) => [{ not_allowed: t("관리자 권한이 없는 계정"), password: t("비밀번호가 틀림"), nobody: t("비밀번호를 넣을 사람이 없었음") }[why]],
    means: ({ why }) => (why === "password"
      ? t("비밀번호를 여러 번 틀려서 관리자 명령이 실행되지 않았습니다.")
      : why === "nobody" ? t("사람 없이 저절로 도는 프로그램이 관리자 명령을 쓰려고 했는데, 비밀번호를 넣을 사람이 없어 실행되지 않았습니다. 누가 비밀번호를 틀린 것은 아닙니다.")
      : t("관리자 권한이 없는 계정이 관리자 명령을 쓰려고 해서 서버가 막았습니다. 모르고 써 본 경우가 많습니다.")),
    advice: ({ why }) => (why === "password"
      ? t("계정 주인에게 잘못 입력했는지 물어보세요. 본인이 아니라면 그 계정의 비밀번호를 바꾸세요.")
      : why === "nobody" ? t("한두 번이면 할 일이 없습니다. 되풀이되면 계정 주인에게 저절로 돌게 해 둔 프로그램이 있는지 물어보세요.")
      : t("그 사람에게 무엇을 하려고 했는지 물어보세요. 꼭 필요한 일이면 관리자가 대신 하거나 권한을 줄 수 있습니다."))
  },
  account_changed: {
    icon: "person",
    title: ({ user = "", what }) => (what === "removed" ? t`${user} 계정이 지워졌습니다` : what === "password" ? t`${user} 계정의 비밀번호가 바뀌었습니다` : t`${user} 계정이 새로 생겼습니다`),
    means: ({ what }) => (what === "removed"
      ? t("이 서버에서 계정이 하나 없어졌습니다. 이제 그 계정으로는 로그인할 수 없습니다.")
      : what === "password"
        ? t("이 계정의 비밀번호가 새로 정해졌습니다. 이전 비밀번호로는 로그인할 수 없습니다.")
        : t("이 서버에 계정이 하나 늘었습니다. 새 프로그램을 설치할 때도 그 프로그램이 쓸 계정이 생깁니다.")),
    advice: t("관리자가 한 일이면 할 일이 없습니다. 아무도 모르는 일이면 보안 담당자에게 알리세요.")
  },
  started: {
    icon: "power",
    title: t("서버가 켜졌습니다"),
    means: t("서버가 새로 켜지거나 다시 시작했습니다. 업데이트한 뒤에 다시 켜는 일이 흔합니다."),
    advice: t("계획한 일이면 할 일이 없습니다. 아무도 다시 켜지 않았다면 전원과 바로 전에 있었던 일을 확인하세요.")
  },
  crashed: {
    icon: "power",
    title: t("서버가 갑자기 꺼졌다가 켜졌습니다"),
    note: ({ off }) => [off && t`기록이 끊긴 시간 ${logSpan(off)}`],
    means: t("제대로 끄는 과정 없이 멈췄습니다. 정전, 전원 부품의 고장, 전원 버튼을 길게 누른 경우, 서버가 스스로 멈춘 경우에 생깁니다. 그때 돌고 있던 작업은 끊겼습니다."),
    advice: t("먼저 정전이 있었는지, 누가 전원을 껐는지 확인하세요. 아니라면 전원 장치와 온도, 메모리를 점검하고, 되풀이되면 서버 제조사에 문의하세요.")
  },
  out_of_memory: {
    icon: "memory",
    title: ({ program, job, job_count: count }, { topic }) => (topic === "jobs"
      ? count > 1 ? t`작업 ${count}개가 메모리 한도를 넘어 멈췄습니다` : job ? t`작업 ${job}번이 메모리 한도를 넘어 멈췄습니다` : t("작업이 메모리 한도를 넘어 멈췄습니다")
      : program ? t`메모리가 부족해 ${program} 프로그램이 종료되었습니다` : t("메모리가 부족해 프로그램이 종료되었습니다")),
    note: ({ program, jobs = [], job_count: count }, { topic }) => [topic === "jobs" && program && t`프로그램 ${program}`, count > 1 && t`작업 번호 ${logNames(jobs.slice(-3), count)}`],
    means: (_, { topic }) => (topic === "jobs"
      ? t("신청한 것보다 메모리를 더 쓰려고 해서 그 작업만 멈췄습니다. 서버에는 문제가 없습니다.")
      : t("쓸 수 있는 메모리가 모두 차서 운영체제가 프로그램 하나를 강제로 끝냈습니다. 서버가 멈추는 것은 막았지만, 그 프로그램이 하던 일은 끊겼습니다.")),
    advice: (_, { topic, level }) => (topic === "jobs"
      ? t("작업 주인에게 메모리를 더 신청해서 다시 제출하라고 알려 주세요.")
      : [level === "bad" && t("서버에 꼭 필요한 프로그램이니 지금 다시 켜져 있는지 먼저 확인하세요."), t("어떤 프로그램이 메모리를 많이 쓰는지 확인하세요. 되풀이되면 한꺼번에 돌리는 일을 줄이거나 메모리를 늘려야 합니다.")])
  },
  program_crashed: {
    icon: "broken",
    title: ({ program }) => (program ? t`${program} 프로그램이 오류로 꺼졌습니다` : t("프로그램이 오류로 꺼졌습니다")),
    means: t("프로그램이 해서는 안 되는 동작을 해서 운영체제가 끝냈습니다. 대부분 그 프로그램 자체의 문제이고, 서버는 계속 돌아갑니다."),
    advice: t("이 프로그램을 쓰던 사람에게 알려 주세요. 여러 프로그램이 번갈아 꺼지면 메모리 부품의 고장일 수 있으니 점검하세요.")
  },
  task_hung: {
    icon: "glass",
    title: ({ program }) => (program ? t`${program} 프로그램이 오래 멈춰 있었습니다` : t("서버의 일부가 오래 멈춰 있었습니다")),
    means: t("오랫동안 아무 일도 하지 못했습니다. 저장소나 디스크가 늦게 답할 때 가장 많이 생기고, 서버가 너무 바쁠 때도 생깁니다."),
    advice: t("같은 때에 저장소나 디스크에 문제가 있었는지 먼저 확인하세요. 서버가 계속 느리면, 돌고 있는 작업이 끝난 뒤 다시 켜야 풀릴 수 있습니다."),
    later: AFTER_START
  },
  kernel_trouble: {
    icon: "server",
    title: t("운영체제에 심각한 오류가 있었습니다"),
    note: ({ what }) => [what],
    means: t("운영체제의 가장 안쪽에서 있어서는 안 될 오류가 났습니다. 장치나 장치를 움직이는 프로그램(드라이버) 때문일 때가 많고, 서버가 멈추거나 이상하게 동작할 수 있습니다."),
    advice: t("돌고 있는 작업이 끝나면 서버를 다시 켜는 것이 안전합니다. 되풀이되면 서버를 관리하는 사람에게 아래 로그 원문을 보여 주세요."),
    later: AFTER_START
  },
  clock_wrong: {
    icon: "clock",
    title: (_, { level }) => (level === "info" ? t("서버의 시계를 바로잡았습니다") : t("서버의 시계가 맞지 않습니다")),
    note: ({ seconds }) => [seconds && t`차이 ${logSpan(seconds)}`],
    means: (_, { level }) => (level === "info"
      ? t("시계가 어긋나 있어서 저절로 맞췄습니다. 그 무렵에 적힌 시간은 조금 다를 수 있습니다.")
      : t("서버마다 시계가 다르면 로그인이나 작업 제출이 안 되고, 파일의 시간이 어긋날 수 있습니다.")),
    advice: (_, { level }) => (level === "info"
      ? t("할 일이 없습니다. 자주 보이면 시간을 알려 주는 서버(NTP) 설정을 확인하세요.")
      : t("시간을 알려 주는 서버(NTP)에 연결되는지 확인하세요. 대개 저절로 맞춰지지만, 계속 보이면 시간 설정을 고쳐야 합니다."))
  },
  disk_full: {
    icon: "disk",
    title: t("저장 공간이 가득 찼습니다"),
    note: ({ place, program }) => [place ? t`위치 ${place}` : program && t`알린 프로그램 ${program}`],
    means: t("빈 공간이 없어 새 파일을 저장하지 못했습니다. 프로그램이 멈추거나 작업 결과가 없어질 수 있습니다."),
    advice: [MAKE_ROOM, t("공간이 남아 있는데도 보이면 파일 개수가 한도에 닿았을 수 있습니다.")]
  },
  service_failed: {
    icon: "gear",
    title: ({ service, name }, { over }) => (mountedAt(service)
      ? over ? t`${mountedAt(service)} 폴더가 끊겼다가 다시 연결되었습니다` : t`${mountedAt(service)} 폴더가 연결되지 않았습니다`
      : over ? t`${service || name} 서비스가 멈췄다가 다시 켜졌습니다` : t`${service || name} 서비스가 멈췄습니다`),
    note: (facts) => [aboutService(facts)],
    // systemd also calls it a service when a program runs for a moment every night and ends.
    means: ({ service, why }) => (mountedAt(service)
      ? t("서버가 디스크나 저장소를 이 폴더에 연결하지 못했습니다. 그동안 폴더는 비어 보이고, 거기에 저장하는 파일은 이 서버의 시스템 디스크에 쌓입니다.")
      : [t("서비스는 서버가 알아서 돌리는 프로그램입니다. 늘 켜져 있는 것도 있고, 정해진 때에 잠깐 돌고 끝나는 것도 있습니다."), LOG_REASONS[why]]),
    advice: ({ service }) => (mountedAt(service)
      ? t("디스크나 저장소 서버가 켜져 있는지 확인하고, 서버를 관리하는 사람에게 그 폴더를 다시 연결(마운트)해 달라고 하세요. 그때까지는 그 폴더를 쓰는 작업을 시작하지 마세요.")
      : t("지금 필요한 서비스인지 확인하고, 필요하면 다시 켜세요. 켜도 바로 멈추면 서버를 관리하는 사람에게 아래 로그 원문을 보여 주세요.")),
    later: ({ service }) => (mountedAt(service)
      ? t("지금은 다시 연결되어 있습니다. 끊겨 있던 동안 그 폴더에 저장한 파일은 보이지 않을 수 있으니, 그때 돌던 작업의 결과를 확인하세요.")
      : t("그 뒤에는 제대로 돌았으니 할 일이 없습니다. 자주 되풀이되면 서버를 관리하는 사람에게 아래 로그 원문을 보여 주세요."))
  },
  // Only what is "bad" starts again and again right now. Anything else may have been a single time.
  service_restarts: {
    icon: "again",
    title: ({ service }, event) => (event.level === "bad" ? t`${service} 서비스가 자꾸 다시 시작됩니다`
      : logOften(event) > 1 ? t`${service} 서비스가 여러 번 다시 시작되었습니다` : t`${service} 서비스가 꺼졌다가 저절로 다시 시작되었습니다`),
    note: (facts) => [aboutService(facts)],
    means: (_, { level }) => (level === "bad"
      ? t("켜졌다가 곧 꺼지기를 되풀이합니다. 설정이 잘못되었거나 필요한 파일이 없을 때 많이 생깁니다.")
      : t("이 서비스가 꺼지면 서버가 저절로 다시 켭니다. 꺼져 있던 동안에는 잠깐 쓸 수 없었을 수 있습니다.")),
    advice: (_, { level }) => (level === "bad"
      ? t("최근에 설정을 바꾸거나 업데이트했다면 그 일을 먼저 살펴보세요. 모르겠으면 서버를 관리하는 사람에게 알리세요.")
      : t("한두 번이면 대개 그대로 두어도 됩니다. 되풀이되면 서버를 관리하는 사람에게 아래 로그 원문을 보여 주세요.")),
    later: t("그 뒤로는 다시 시작되지 않았습니다. 자주 되풀이되면 서버를 관리하는 사람에게 아래 로그 원문을 보여 주세요.")
  },
  disk_error: {
    icon: "disk",
    title: ({ disk, what }) => (!disk ? t("디스크에 오류가 있습니다") : what === "missing" ? t`${disk} 디스크를 찾지 못했습니다` : t`${disk} 디스크에 오류가 있습니다`),
    note: ({ what }) => [LOG_DISKS[what]],
    means: ({ what }) => (what === "timeout" ? t("디스크가 제때 답하지 않았습니다. 디스크나 케이블, 연결하는 부품의 고장일 수 있습니다.")
      : what === "missing" ? t("서버가 켜질 때 쓰려던 디스크가 나타나지 않았습니다. 디스크가 빠졌거나 고장 났을 때, 또는 전에 없앤 디스크가 설정에 남아 있을 때 생깁니다.") : DISK_WEAK),
    advice: ({ what }) => (what === "missing" ? t("디스크가 제대로 꽂혀 있는지 확인하세요. 일부러 뺀 디스크이면 서버를 관리하는 사람에게 설정(/etc/fstab)에서 지워 달라고 하세요.") : CHANGE_DISK)
  },
  memory_error: {
    icon: "memory",
    title: (_, { level }) => (level === "bad" ? t("메모리에서 고치지 못한 오류가 났습니다") : t("메모리에서 오류가 났지만 바로 고쳐졌습니다")),
    note: ({ place }) => [place],
    means: (_, { level }) => (level === "bad"
      ? t("메모리나 CPU에서 서버가 스스로 고칠 수 없는 오류가 났습니다. 프로그램이 꺼지거나 서버가 갑자기 멈출 수 있습니다.")
      : t("서버가 메모리의 작은 오류를 찾아 스스로 고쳤습니다. 계산 결과에는 영향이 없습니다. 가끔은 괜찮지만, 계속 늘어나면 부품이 약해지고 있다는 신호입니다.")),
    advice: (_, { level }) => (level === "bad"
      ? t("중요한 일은 다른 서버로 옮기세요. 서버 제조사에 점검과 교체를 문의하고, 아래 로그 원문을 함께 보내세요.")
      : t("며칠 동안 횟수가 늘어나는지 지켜보세요. 계속 늘어나면 서버 제조사에 메모리 교체를 문의하세요."))
  },
  device_error: {
    icon: "chip",
    title: (_, { level }) => (level === "bad" ? t("장치 연결에서 고치지 못한 오류가 났습니다") : t("장치 연결에서 작은 오류가 있었습니다")),
    note: ({ place }) => [place && t`장치 ${place}`],
    means: (_, { level }) => (level === "bad"
      ? t("그래픽카드나 네트워크 카드처럼 서버에 꽂힌 장치와 제대로 통신하지 못했습니다. 그 장치가 멈추거나 서버가 꺼질 수 있습니다.")
      : t("그래픽카드나 네트워크 카드처럼 서버에 꽂힌 장치와 주고받는 신호가 잠깐 깨졌습니다. 바로 다시 보내서 잃어버린 것은 없습니다.")),
    advice: (_, { level }) => (level === "bad"
      ? t("그 장치가 지금 동작하는지 확인하세요. 서버 제조사에 점검을 문의하고, 아래 로그 원문을 함께 보내세요.")
      : t("가끔이면 그대로 두어도 됩니다. 계속 늘어나면 다음 점검 때 서버를 끄고 카드를 다시 꽂아 보거나 제조사에 문의하세요."))
  },
  gpu_error: {
    icon: "card",
    title: ({ what }, { level }) => (what === "switch" ? t("GPU끼리 잇는 장치에 오류가 있습니다") : level === "bad" ? t("GPU에 고장이 의심되는 오류가 있습니다") : level === "warn" ? t("GPU가 오류를 알렸습니다") : t("GPU를 쓰던 프로그램에서 오류가 났습니다")),
    note: ({ xid, sxid, place }) => [(xid || sxid) && t`오류 번호 ${xid || sxid}`, place],
    means: ({ xid, what }, { level }) => LOG_GPU[GPU_ALIKE[xid] || xid] || LOG_GPU_WORDS[what] || (level === "bad"
      ? t("GPU나 GPU를 움직이는 프로그램(드라이버)에 문제가 있습니다. 그 GPU를 쓰는 작업이 실패할 수 있습니다.")
      : level === "warn"
        ? t("GPU나 GPU를 움직이는 프로그램(드라이버)이 문제를 알렸습니다. 한 번으로는 고장이라고 할 수 없습니다.")
        : t("GPU에서 돌던 프로그램이 잘못된 동작을 해서 멈췄습니다. 대부분 GPU는 괜찮고 프로그램을 고치면 됩니다.")),
    advice: ({ xid, sxid }, { level }) => ([63, 154].includes(Number(xid))
      ? t("작업이 없을 때 서버를 한 번 다시 켜세요. 되풀이되면 서버 제조사에 문의하세요.")
      : !xid && !sxid && level !== "info"
        ? t("그 GPU를 쓰는 작업이 끝나면 서버를 다시 켜 보세요. 또 나타나면 서버 제조사에 아래 로그 원문을 보내고 점검을 문의하세요.")
      : level === "bad"
        ? t("그 GPU를 쓰는 작업이 끝나면 서버를 다시 켜 보세요. 또 나타나면 서버 제조사에 오류 번호를 알려 주고 점검을 문의하세요.")
        : level === "warn"
          ? t("되풀이되는지 지켜보세요. 자주 나오면 서버 제조사에 오류 번호를 알려 주고 점검을 문의하세요.")
          : t("그 프로그램을 쓰던 사람에게 알려 주세요. 여러 사람의 프로그램이 같은 GPU에서만 오류가 나면 그 GPU를 점검하세요.")),
    later: t("GPU가 지금은 괜찮다고 알렸습니다. 되풀이되면 서버 제조사에 점검을 문의하세요.")
  },
  driver_mismatch: {
    icon: "card",
    title: (_, { over }) => (over ? t("GPU 드라이버가 어긋나 있었습니다") : t("GPU 드라이버를 바꾼 뒤 서버를 다시 켜지 않았습니다")),
    means: t("GPU를 움직이는 프로그램(드라이버)의 파일은 새 버전인데, 지금 돌고 있는 것은 전 버전입니다. 대개 업데이트한 뒤에 생기고, 새로 시작하는 작업은 GPU를 쓰지 못할 수 있습니다."),
    advice: t("돌고 있는 작업이 끝나면 서버를 다시 켜세요. 컨테이너 안에서만 그렇다면 그 컨테이너의 드라이버 버전을 서버와 맞추세요."),
    later: t("그 뒤에 서버를 다시 켜서 할 일이 없습니다.")
  },
  too_hot: {
    icon: "heat",
    title: ({ disk, off }, { over }) => (off ? t("서버가 너무 뜨거워 스스로 꺼졌습니다")
      : disk ? over ? t`${disk} 디스크가 한동안 뜨거웠습니다` : t`${disk} 디스크가 너무 뜨겁습니다`
      : over ? t("서버가 뜨거웠다가 식었습니다") : t("서버가 너무 뜨겁습니다")),
    note: ({ what }) => [what],
    means: ({ disk, off }) => (off ? t("온도가 위험한 한도에 닿아, 부품이 상하지 않도록 서버가 스스로 전원을 껐습니다. 그때 돌고 있던 작업은 끊겼습니다.")
      : disk ? t("디스크가 견딜 수 있는 온도를 넘었다고 알렸습니다. 파일은 아직 괜찮지만, 뜨거운 채로 오래 쓰면 일찍 고장 납니다.")
      : t("온도가 한도를 넘어 CPU가 스스로 속도를 낮췄습니다. 고장을 막으려는 동작이지만, 그동안 작업이 느려집니다.")),
    advice: ({ off }) => (off ? t("전산실 온도와 에어컨을 바로 확인하세요. 팬이 모두 도는지, 먼지나 물건이 바람길을 막지 않는지도 보세요. 까닭을 찾기 전에 켜면 또 꺼질 수 있습니다.") : COOL_DOWN),
    later: ({ disk, off }) => (off ? t("서버는 다시 켜졌습니다. 까닭이 남아 있으면 또 꺼지니, 팬과 먼지, 전산실 온도를 꼭 확인하세요.")
      : disk ? t("몇 시간째 뜨겁다는 기록이 없습니다. 되풀이되면 팬과 먼지, 전산실 온도를 확인하세요.")
      : t("지금은 식어서 할 일이 없습니다. 되풀이되면 팬과 먼지, 전산실 온도를 확인하세요."))
  },
  file_system_error: {
    icon: "file",
    title: t("디스크의 파일 구조가 손상되었습니다"),
    note: ({ device }) => [device && t`장치 ${device}`],
    means: t("파일이 어디에 있는지 적어 둔 정보가 망가졌습니다. 파일이 열리지 않거나, 더 망가지지 않도록 서버가 쓰기를 막을 수 있습니다. 디스크 고장 때문일 때도 많습니다."),
    advice: t("먼저 읽을 수 있는 중요한 파일을 다른 곳에 복사하세요. 쓰고 있는 디스크를 그대로 검사하거나 고치면 더 망가질 수 있으니, 복구는 잘 아는 사람에게 맡기세요.")
  },
  storage_silent: {
    icon: "stack",
    title: ({ server }, { over }) => (server
      ? over ? t`${server} 저장소가 끊겼다가 다시 연결되었습니다` : t`${server} 저장소가 응답하지 않습니다`
      : over ? t("저장소가 끊겼다가 다시 연결되었습니다") : t("저장소가 응답하지 않습니다")),
    means: STORAGE_GONE,
    advice: BRING_STORAGE,
    later: t("지금은 연결되어 있어 할 일이 없습니다. 되풀이되면 네트워크와 저장소 서버를 확인하세요.")
  },
  storage_evicted: {
    icon: "stack",
    title: t("저장소가 이 서버의 연결을 끊었습니다"),
    note: ({ target }) => [target && t`저장소 ${target}`],
    means: t("저장소가 이 서버의 답을 제때 받지 못해 연결을 정리했습니다. 대개 저절로 다시 연결되지만, 그 순간 파일을 쓰던 작업은 실패했을 수 있습니다."),
    advice: t("그 시간에 이 서버에서 돌던 작업의 결과 파일이 제대로 있는지 확인하세요. 되풀이되면 네트워크를 점검하세요.")
  },
  client_dropped: {
    icon: "stack",
    title: ({ client_count: count }) => (count > 1 ? t`저장소가 답하지 않는 서버 ${count}대의 연결을 끊었습니다` : t("저장소가 답하지 않는 서버의 연결을 끊었습니다")),
    note: ({ clients = [], client_count: count }) => [logNodes(clients, count, 3)],
    means: (_, { level }) => (level === "info"
      ? t("저장소를 쓰던 서버가 한동안 아무 말이 없어 연결을 정리했습니다. 그 서버를 끄거나 다시 켰을 때 늘 생깁니다.")
      : t("저장소를 쓰던 서버가 잡고 있던 파일을 제때 놓지 않아 연결을 끊었습니다. 그 서버에서 그 파일을 쓰던 작업은 실패했을 수 있습니다.")),
    advice: (_, { level }) => (level === "info"
      ? t("일부러 껐던 서버이면 할 일이 없습니다. 아니라면 그 서버가 켜져 있는지 확인하세요.")
      : t("아래 주소의 서버가 켜져 있는지, 너무 바쁘지 않은지 확인하세요. 되풀이되면 그 서버의 네트워크를 점검하세요."))
  },
  path_lost: {
    icon: "stack",
    title: (_, { over, level }) => (over ? t("저장소로 가는 길이 끊겼다가 돌아왔습니다") : level === "bad" ? t("저장소로 가는 길이 모두 끊겼습니다") : t("저장소로 가는 길 일부가 끊겼습니다")),
    means: (_, { over, level }) => (level === "bad" && !over
      ? t("서버와 저장 장비를 잇는 선이 여러 개인데 모두 끊겼습니다. 그 저장소의 파일을 쓰는 작업은 멈추거나 실패합니다.")
      : t("서버와 저장 장비를 잇는 선이 여러 개인데 그 일부가 끊겼습니다. 남은 선으로 계속 쓸 수 있지만, 그것마저 끊기면 저장소를 쓸 수 없습니다.")),
    advice: t("서버와 저장 장비 사이의 선과 꽂는 부품, 그 사이의 스위치를 확인하세요. 저장 장비의 화면에 고장 표시가 있는지도 보세요."),
    later: t("지금은 모두 연결되어 있어 할 일이 없습니다. 되풀이되면 선과 꽂는 부품을 바꿔 보세요.")
  },
  card_trouble: {
    icon: "plug",
    title: ({ card = "" }) => t`${card} 네트워크 카드에 문제가 있습니다`,
    note: ({ what }) => [what === "cable" && t("케이블이나 꽂는 부품의 이상")],
    means: ({ what }) => (what === "cable"
      ? t("네트워크 카드가 자기에게 꽂힌 케이블이나 부품이 이상하다고 알렸습니다. 그 카드로 하는 통신이 끊기거나 느려질 수 있습니다.")
      : t("네트워크 카드가 보내라는 자료를 제때 보내지 못했습니다. 카드나 카드를 움직이는 프로그램(드라이버)이 멈췄을 때 생기고, 그동안 이 서버의 통신이 끊깁니다.")),
    advice: ({ what }) => (what === "cable"
      ? t("케이블을 다시 꽂아 보고, 그래도 되풀이되면 케이블을 바꿔 보세요.")
      : t("대개 카드를 저절로 다시 시작해 풀립니다. 통신이 돌아오지 않으면 서버를 다시 켜고, 되풀이되면 카드의 펌웨어를 업데이트하거나 서버 제조사에 문의하세요."))
  },
  table_full: {
    icon: "list",
    title: ({ what }) => (what === "neighbours" ? t("서버가 다른 서버들의 주소를 다 적어 두지 못합니다") : t("네트워크 연결이 너무 많아 새 연결을 버렸습니다")),
    means: ({ what }) => (what === "neighbours"
      ? t("서버는 자주 만나는 다른 서버의 주소를 표에 적어 두는데, 그 표가 가득 찼습니다. 서버가 많은 클러스터에서 생기고, 어떤 서버에는 가끔 연결되지 않습니다.")
      : t("서버가 한꺼번에 기억할 수 있는 연결의 수를 넘었습니다. 그동안 새로 접속하는 사람과 프로그램이 이유 없이 거절당합니다.")),
    advice: ({ what }) => (what === "neighbours"
      ? t("서버를 관리하는 사람에게 주소 표의 한도(gc_thresh)를 서버 수에 맞게 늘려 달라고 하세요.")
      : t("어떤 프로그램이 연결을 많이 여는지 확인하고, 서버를 관리하는 사람에게 한도(nf_conntrack_max)를 늘려 달라고 하세요."))
  },
  accounts_silent: {
    icon: "person",
    title: (_, { over }) => (over ? t("계정 서버와 연결이 끊겼다가 돌아왔습니다") : t("계정 서버와 연결이 끊겼습니다")),
    means: t("이 서버는 사람들의 계정을 다른 서버(LDAP)에 물어보는데, 답을 듣지 못했습니다. 그동안 처음 로그인하는 사람은 들어오지 못하고, 파일 주인의 이름이 숫자로 보일 수 있습니다."),
    advice: t("계정 서버가 켜져 있는지, 네트워크가 연결되어 있는지 확인하세요. 여러 서버에서 같은 때에 생겼으면 계정 서버부터 보세요."),
    later: t("지금은 연결되어 있어 할 일이 없습니다. 자주 되풀이되면 계정 서버와 네트워크를 확인하세요.")
  },
  cable_out: {
    icon: "plug",
    title: ({ card = "" }, { over, level }) => (over ? t`${card} 네트워크 연결이 끊겼다가 돌아왔습니다` : level === "bad" ? t`${card} 네트워크 연결이 자꾸 끊깁니다` : t`${card} 네트워크 연결이 끊겼습니다`),
    means: (_, { level }) => (level === "bad"
      ? t("신호가 끊겼다 이어지기를 되풀이합니다. 선이나 꽂는 부품이 상했을 때 많이 생기고, 그동안 통신이 느리거나 끊깁니다.")
      : t("네트워크 선을 꽂는 자리에서 신호가 사라졌습니다. 선이 빠졌거나, 맞은편 스위치나 서버가 꺼졌을 때 생깁니다.")),
    advice: (_, { level }) => (level === "bad"
      ? t("선을 다시 꽂아 보고, 그래도 되풀이되면 선이나 꽂는 부품을 바꿔 보세요.")
      : t("일부러 뺀 것이 아니면 선이 양쪽에 잘 꽂혀 있는지 확인하세요. 쓰지 않는 연결이면 그대로 두어도 됩니다.")),
    later: t("지금은 연결되어 있어 할 일이 없습니다. 되풀이되면 선을 다시 꽂거나 바꿔 보세요.")
  },
  node_silent: {
    icon: "server",
    title: ({ nodes = [], node_count: count = nodes.length }, { over }) => (count === 1
      ? over ? t`${serverName(nodes[0])} 노드가 응답하지 않다가 돌아왔습니다` : t`${serverName(nodes[0])} 노드가 응답하지 않습니다`
      : over ? t`노드 ${count}대가 응답하지 않다가 돌아왔습니다` : t`노드 ${count}대가 응답하지 않습니다`),
    note: ({ nodes = [], node_count: count = nodes.length }) => [count > 1 && logNodes(nodes, count, 3)],
    means: t("작업을 나눠 주는 Slurm이 이 서버의 대답을 듣지 못했습니다. 서버가 꺼졌거나, 네트워크가 끊겼거나, 너무 바쁠 때 생깁니다. 그곳에서 돌던 작업은 실패할 수 있습니다."),
    advice: WAKE_NODE,
    later: t("지금은 응답하고 있어 할 일이 없습니다. 되풀이되면 그 서버의 네트워크를 확인하고, 너무 바쁘지 않은지 보세요.")
  },
  node_out: {
    icon: "server",
    title: ({ nodes = [], node_count: count = nodes.length }, { over }) => (count === 1
      ? over ? t`${serverName(nodes[0])} 노드가 작업을 받지 않다가 다시 받습니다` : t`${serverName(nodes[0])} 노드에 새 작업이 가지 않습니다`
      : over ? t`노드 ${count}대가 작업을 받지 않다가 다시 받습니다` : t`노드 ${count}대에 새 작업이 가지 않습니다`),
    note: ({ what, nodes = [], node_count: count = nodes.length }) => [LOG_NODE_OUT[what]?.[0], count > 1 && logNodes(nodes, count, 3)],
    means: ({ what }) => LOG_NODE_OUT[what]?.[1] || t("Slurm이 이 노드에 문제가 있다고 보고 새 작업을 보내지 않습니다."),
    advice: ({ what }) => LOG_NODE_OUT[what]?.[2] || t("아래 로그 원문에 적힌 까닭을 확인하고, 고친 뒤 Slurm을 관리하는 사람에게 이 노드를 다시 쓰게 해 달라고 하세요."),
    later: t("지금은 다시 작업을 받고 있어 할 일이 없습니다. 되풀이되면 까닭을 찾아보세요.")
  },
  conf_differs: {
    icon: "file",
    title: ({ nodes = [], node_count: count = nodes.length }) => (count === 1 ? t`${serverName(nodes[0])} 노드의 Slurm 설정이 다릅니다` : t`노드 ${count}대의 Slurm 설정이 다릅니다`),
    note: ({ nodes = [], node_count: count = nodes.length }) => [count > 1 && logNodes(nodes, count, 3)],
    means: t("Slurm의 설정 파일(slurm.conf)은 모든 서버에서 같아야 합니다. 다르면 작업이 시작되지 않거나 이상하게 끝날 수 있습니다. 설정을 고치고 모든 서버에 나눠 주지 않았을 때 생깁니다."),
    advice: t("Slurm을 관리하는 사람에게 관리 서버의 slurm.conf를 이 노드들에도 넣고 slurmd 서비스를 다시 시작해 달라고 하세요.")
  },
  slurm_apart: {
    icon: "away",
    title: ({ what }, { over }) => (over ? t("Slurm의 프로그램끼리 연결이 끊겼다가 돌아왔습니다")
      : { accounts: t("Slurm이 사용 기록 서비스에 연결하지 못합니다"), database: t("Slurm의 사용 기록 데이터베이스가 답하지 않습니다"), controller: t("이 서버가 Slurm의 관리 서버에 연결하지 못했습니다") }[what]
        || t("Slurm의 프로그램끼리 연결이 끊겼습니다")),
    means: ({ what }) => (what === "controller"
      ? t("작업을 나눠 주는 서버에 닿지 못해, 이 서버는 새 작업을 받을 수 없습니다. 관리 서버가 꺼졌거나 네트워크가 끊겼을 때 생깁니다.")
      : t("끝난 작업과 사용량을 적어 두는 곳에 닿지 못합니다. 돌고 있는 작업은 계속되지만, 오래가면 지난 작업과 사용량이 기록에서 빠질 수 있습니다.")),
    advice: ({ what }) => (what === "controller"
      ? t("관리 서버가 켜져 있는지, 그 서버에서 slurmctld 서비스가 돌고 있는지 확인하세요. 돌고 있으면 두 서버 사이의 네트워크와 방화벽을 보세요.")
      : what === "database" ? t("데이터베이스(MariaDB나 MySQL)가 돌고 있는지, 그 서버의 저장 공간이 남아 있는지 확인하세요.")
        : t("slurmdbd 서비스와 그 데이터베이스(MariaDB나 MySQL)가 돌고 있는지 확인하세요.")),
    later: t("지금은 다시 연결되어 있어 할 일이 없습니다. 되풀이되면 Slurm을 관리하는 사람에게 아래 로그 원문을 보여 주세요.")
  },
  trust_lost: {
    icon: "key",
    title: t("Slurm의 서버들이 서로를 믿지 못합니다"),
    note: ({ what }) => [{ clock: t("시계가 서로 다름"), key: t("열쇠 파일이 서로 다름"), off: t("munge가 꺼져 있음") }[what]],
    means: ({ what }) => [
      t("Slurm의 서버들은 munge라는 프로그램으로 서로가 진짜인지 확인합니다. 이 확인이 되지 않으면 그 서버에서는 작업이 돌지 않습니다."),
      { clock: t("이번에는 상대 서버의 시계가 너무 달라서 거절했습니다."), key: t("이번에는 두 서버의 열쇠 파일이 달라서 거절했습니다."), off: t("이번에는 이 서버의 munge가 돌고 있지 않습니다.") }[what]
    ],
    advice: ({ what }) => ({
      clock: t("서버들의 시계가 맞는지 확인하고, 시간을 알려 주는 서버(NTP)에 연결되게 하세요."),
      key: t("Slurm을 관리하는 사람에게 모든 서버의 열쇠 파일(/etc/munge/munge.key)을 같은 것으로 맞추고 munge 서비스를 다시 시작해 달라고 하세요."),
      off: t("이 서버에서 munge 서비스를 켠 뒤 Slurm의 서비스를 다시 시작하세요.")
    }[what] || t("서버들의 시계가 맞는지, munge 서비스가 돌고 있는지 확인하세요."))
  },
  problem: {
    icon: (facts) => aboutProblem(facts).icon,
    title: ({ title }) => fromServer(title),
    note: ({ detail }) => [fromServer(detail)],
    means: (facts) => aboutProblem(facts).means,
    advice: (facts) => aboutProblem(facts).advice,
    later: (facts) => aboutProblem(facts).later || t("지금은 해결되어 할 일이 없습니다. 자주 되풀이되면 까닭을 찾아보세요.")
  },
  other_error: {
    icon: "words",
    title: ({ program }) => (!program || program === "kernel" ? t("운영체제가 오류를 알렸습니다") : t`${program} 프로그램이 오류를 알렸습니다`),
    note: ({ text }) => [text],
    means: t("D-aquila가 아직 뜻을 모르는 오류입니다. 심각할 수도 있고 아닐 수도 있어서 프로그램이 남긴 문장을 그대로 보여 드립니다."),
    advice: t("이 서버나 프로그램에 이상한 점이 있었다면 서버를 관리하는 사람에게 이 문장을 보여 주세요. 아무 이상이 없고 다시 나타나지 않으면 그대로 두어도 됩니다.")
  },
  other_warning: {
    icon: "words",
    title: ({ program }) => (!program || program === "kernel" ? t("운영체제가 주의할 점을 알렸습니다") : t`${program} 프로그램이 주의할 점을 알렸습니다`),
    note: ({ text }) => [text],
    means: t("프로그램이 참고하라고 남긴 문장입니다. 대부분 당장 문제가 되지 않습니다."),
    advice: t("보통은 할 일이 없습니다. 이 프로그램에 이상한 점이 있을 때 참고하세요.")
  }
};
// The names of the facts in an opened row. What the title or the explanation says in words is not here.
const LOG_FACTS = {
  from: [t("접속한 주소")], user: [t("계정")], users: [t("계정"), (users, { user_count }) => logNames(users, user_count)], as: [t("명령을 실행한 권한")],
  service: [t("서비스", "one")], name: [t("서비스 설명")], program: [t("프로그램")], job: [t("작업 번호")], jobs: [t("작업 번호"), (jobs, { job_count }) => logNames(jobs, job_count)], disk: [t("디스크")], card: [t("네트워크 카드")], device: [t("장치")], place: [t("위치")],
  xid: [t("오류 번호 (Xid)")], sxid: [t("오류 번호 (SXid)")], clients: [t("연결이 끊긴 서버"), (clients, { client_count }) => logNodes(clients, client_count)], server: [t("저장소")], target: [t("저장소")], nodes: [t("노드"), (nodes, { node_count }) => logNodes(nodes, node_count)]
};

function logSay(event, part) {
  // A server that is newer than this page may know more kinds.
  const words = LOG_KINDS[event.kind] || LOG_KINDS[event.level === "info" ? "other_warning" : "other_error"];
  const said = part === "advice" && event.over && words.later ? words.later : words[part];
  const text = typeof said === "function" ? said(event.facts, event) : said;
  return Array.isArray(text) ? text.filter(Boolean).join(part === "note" ? " · " : " ") : text || "";
}

const LOG_LEVELS = ["bad", "warn", "info"]; // as the strip counts them
const logBox = ({ level, over }) => (level === "info" ? "know" : level === "bad" && !over ? "now" : "watch");
const logTone = (event) => (event.over ? "ok" : LOG_BOXES[logBox(event)][0]);
// A problem that D-aquila watches goes on since it began.
const logWhen = (event) => (event.kind === "problem" && !event.over ? event.first : event.last);
const logOften = ({ count, facts }) => Math.max(count, facts.times || 0);

// --- the answers of the server, and what the reader chose -------------------------------------

let logData = null; // the last answer
let logChanges = null; // the change log, on the second tab, and when it came
let logQuestion = null; // the one that is on its way
let logTrouble = ""; // why the last one had no answer
let logProblems = []; // what the alarms say is wrong now, whether the logs speak of it or not
let logRetries = false; // somebody pressed "try again", and waits for it
let logSoon = 0;
let logTab = "happened";
let logHours = LOG_HOURS[localStorage.getItem("logHours")] ? Number(localStorage.getItem("logHours")) : 24;
let logColumns = []; // the strip as it is drawn: how much of each level is in each column
let logGrip = null; // where a finger or the mouse went down on the strip, and what was chosen before
const logChoice = { box: "", topic: "", host: "", words: "", from: 0, to: 0 };
const logOpened = new Set(); // ids of rows, and keys of folds
const logTexts = new WeakMap(); // what the search looks in, by event
const logTimes = new WeakMap(); // when it happened, by event
const logBoxLines = new WeakMap(); // the lines that a box shows, and what they were chosen by

const inLogs = () => currentView === "logs";
const isLogChosen = () => Object.values(logChoice).some(Boolean);

function openLogs() {
  keepLogPlace(drawLogs);
  loadLogs();
}

// What one person looked for and found is not for the next one who signs in here.
function resetLogs() {
  hideLogs();
  element("logOrdinary").open = false;
  logTab = "happened";
  logOpened.clear();
  forgetLogChoice();
}

// Whoever signs out leaves no line of the logs behind, also not where nobody sees it. What was chosen waits for the same person.
function hideLogs() {
  clearTimeout(logSoon);
  [logData, logChanges, logQuestion, logTrouble, logRetries, logGrip, logProblems] = [null, null, null, "", false, null, []];
  ["logVerdict", "logNow", "logWhose", "logBoxes", "logTicks", "logSince", "logTopics", "logHost", "logResult", "logSources", "logNotes", "logOrdinaryLines", "logChangesNote"].forEach((id) => put(id, ""));
  ["logStrip", "logList", "logChanges", "logOrdinaryCount"].forEach((id) => element(id).replaceChildren());
  element("logStrip").removeAttribute("aria-valuetext");
  logBoxLines.delete(element("logOrdinaryLines"));
}

// Whoever comes back wants to know first what happened.
function leaveLogs() {
  logTab = "happened";
  logTrouble = "";
}

function forgetLogChoice(keep = {}) {
  Object.assign(logChoice, { box: "", topic: "", host: "", words: "", from: 0, to: 0, ...keep });
  element("logSearch").value = "";
}

async function loadLogs() {
  if (document.hidden || !can("ops.view")) return;
  const hours = logTab === "happened" ? logHours : 0;
  if (logQuestion?.hours === hours) return;
  clearTimeout(logSoon);
  const question = { hours };
  logQuestion = question;
  try {
    const [answer, now] = await Promise.all([
      apiGet(hours ? `/api/logs?hours=${hours}` : "/api/audit?limit=120", 20000), hours ? apiGet("/api/problems").catch(() => null) : null
    ]);
    if (question !== logQuestion) return;
    if (hours) logProblems = Array.isArray(now?.problems) ? now.problems : [];
    if (hours) takeLogs(answer);
    else takeLogChanges(answer);
    logTrouble = "";
  } catch (error) {
    if (question !== logQuestion) return;
    logTrouble = error.message;
  }
  logQuestion = null;
  logRetries = false;
  keepLogPlace(drawLogs);
  // The first reading takes a while, and nobody should wait 15 seconds for the rest of it.
  if (hours && logData && !logData.ready && !logTrouble) logSoon = setTimeout(() => inLogs() && loadLogs(), 3000);
}

// A row is known by its key. Two with the same one would leave one behind after every answer.
function differLogKeys(items, name) {
  const keys = new Set();
  items.forEach((item) => {
    while (keys.has(item[name])) item[name] += "+";
    keys.add(item[name]);
  });
  return keys;
}

function takeLogs(answer) {
  const ids = differLogKeys(answer.events, "id");
  // News light up for a moment. After a change of the time everything would be news.
  const known = logData?.ready && logData.hours === answer.hours ? new Set(logData.events.map((event) => event.id)) : ids;
  const news = new Set([...ids].filter((id) => !known.has(id)));
  logData = { ...answer, news, arrived: Date.now() };
  findLogTimes(answer);
}

// The server counts something in every column of the strip in which it happened, and what D-aquila noticed itself in all of them from its start to its
// end. Of everything else at most the 20 newest lines come along, and not all of them count. So the strip decides: where it has more of a level than the
// lines explain, that is something which had begun before and has older lines. Then a click on a column finds what the column shows.
function findLogTimes({ events, strip, now }) {
  const middles = (from, to) => strip.map((_, column) => logStart() + (column + 0.5) * logStep()).filter((time) => time > from && time < to);
  const inStrip = (time, level) => strip[logColumnOf(time)]?.[LOG_LEVELS.indexOf(level)] || 0;
  const explained = strip.map(() => [0, 0, 0]);
  events.forEach((event) => {
    const { kind, level, first, last, lines, ended } = event;
    const times = [first, last, ...lines.map((line) => line.time)].filter((time) => inStrip(time, level));
    if (kind === "problem") times.push(...middles(first, ended ?? now), ended ?? now);
    logTimes.set(event, times);
    new Set(times.map(logColumnOf)).forEach((column) => { if (explained[column]) explained[column][LOG_LEVELS.indexOf(level)] += 1; });
  });
  events.filter(({ kind }) => kind !== "problem").forEach((event) => {
    const oldest = event.lines.length ? event.lines[event.lines.length - 1].time : event.last;
    logTimes.get(event).push(...middles(event.first, oldest).filter((time) => inStrip(time, event.level) > explained[logColumnOf(time)][LOG_LEVELS.indexOf(event.level)]));
  });
}

document.addEventListener("visibilitychange", () => {
  const signedIn = !element("appShell").classList.contains("locked");
  if (!document.hidden && inLogs() && signedIn) openLogs();
});

const wasThenInLog = (event) => logTimes.get(event).some((time) => time >= logChoice.from && time < logChoice.to);

function logText(event) {
  if (!logTexts.has(event)) {
    const said = [logSay(event, "title"), logSay(event, "note"), serverName(event.host), event.host, ...Object.values(event.facts).flat(), ...event.lines.flatMap(({ source, text }) => [source, text])];
    logTexts.set(event, said.join("\n").toLowerCase());
  }
  return logTexts.get(event);
}

const hasLogWords = (text) => logChoice.words.toLowerCase().split(/\s+/).every((word) => text.includes(word));

// The numbers on the boxes, the topics and the columns say what a click on them would show. So each of them leaves its own choice out.
function fitsInLog(event, without) {
  const { box, topic, host, words, to } = { ...logChoice, [without]: "" };
  return (!box || logBox(event) === box) && (!topic || event.topic === topic) && (!host || event.host === host)
    && (!to || wasThenInLog(event)) && (!words || hasLogWords(logText(event)));
}

function groupLog(events, nameOf) {
  const groups = new Map();
  events.forEach((event) => groups.set(nameOf(event), [...(groups.get(nameOf(event)) || []), event]));
  return groups;
}

// --- times ------------------------------------------------------------------------------------

// The clock of this computer may be wrong, so only the time that passed since the answer is taken from it.
const logNow = () => (logData ? logData.now + (Date.now() - logData.arrived) / 1000 : Date.now() / 1000);
const logMidnight = () => new Date(logNow() * 1000).setHours(0, 0, 0, 0) / 1000;
// The clock, and the date as well when it was not today.
const logClock = (seconds) => Charts.clock(seconds, seconds < logMidnight() ? 2 * 86400 : 0);
// An answer comes every 15 seconds. After two minutes without one nobody knows how it is now.
const isLogOld = () => logNow() - logData.now > 120;
const logStale = (seconds) => t`${logClock(seconds)}에 불러온 내용입니다. 새로 불러오지 못했습니다: ${logTrouble}`;

function logAgo(seconds) {
  const passed = Math.max(logNow() - seconds, 0);
  if (passed < 60) return t("방금");
  if (passed < 3600) return t`${Math.floor(passed / 60)}분 전`;
  if (passed < 86400) return t`${Math.floor(passed / 3600)}시간 전`;
  return t`${Math.round((logMidnight() - new Date(seconds * 1000).setHours(0, 0, 0, 0) / 1000) / 86400)}일 전`;
}

function logDay(seconds) {
  const day = new Date(seconds * 1000).setHours(0, 0, 0, 0);
  if (day / 1000 >= logMidnight()) return t("오늘");
  if (day === new Date(logNow() * 1000 - 86400000).setHours(0, 0, 0, 0)) return t("어제");
  return new Date(day).toLocaleDateString(LOCALE, { month: "long", day: "numeric", weekday: "long" });
}

const logTime = (seconds) => `<time datetime="${new Date(seconds * 1000).toISOString()}"></time>`;

// "3분 전" changes all the time, while what stands around it does not.
function showLogTimes() {
  document.querySelectorAll(".log-page time, .part-page time").forEach((item) => {
    const seconds = Date.parse(item.dateTime) / 1000;
    const text = `<b>${logAgo(seconds)}</b><small>${logClock(seconds)}</small>`;
    if (written.get(item) !== text) item.innerHTML = text;
    written.set(item, text);
  });
}

// --- the top: how it is, in one sentence ------------------------------------------------------

function drawLogs() {
  if (!inLogs()) return;
  document.querySelectorAll("[data-log-tab]").forEach((button) => {
    const chosen = button.dataset.logTab === logTab;
    button.classList.toggle("active", chosen);
    button.setAttribute("aria-selected", String(chosen));
  });
  document.querySelectorAll("[data-log-panel]").forEach((panel) => { panel.hidden = panel.dataset.logPanel !== logTab; });
  if (logTab === "changes") {
    drawLogChanges();
    return;
  }
  put("logHours", Object.entries(LOG_HOURS).map(([hours, text]) => `<button id="logHours-${hours}" type="button" data-log-hours="${hours}" aria-pressed="${Number(hours) === logHours}">${text}</button>`).join(""));
  element("logHappened").classList.toggle("waiting", !!logData && logData.hours !== logHours && !logTrouble);
  drawLogTop();
  // Where there is nothing to choose from, there are no choices.
  const some = !!logData?.events.length;
  element("logStrip").parentElement.hidden = !some;
  element("logTopics").hidden = !some;
  element("logChoices").hidden = !some && !logData?.ordinary.lines.length;
  element("logList").hidden = !logData || isLogSilent(logData);
  element("logEnd").hidden = !logData;
  if (!logData) return;
  drawLogStrip();
  drawLogChoices();
  drawLogList();
  drawLogEnd();
}

// Nothing was read. That is not the same as: nothing happened.
const isLogSilent = ({ sources, events, ordinary }) => sources.length > 0 && !sources.some((source) => source.status === "ok") && !events.length && !ordinary.lines.length;

// What was not read, or not all of it. The end of the page says why, and the first sentence is less certain. Every server lacks some of the files, which
// is no reason to worry as long as something else was read.
function logUnread({ sources }) {
  const works = sources.some((source) => source.status === "ok");
  return sources.filter(({ status }) => status === "limited" || (!works && status === "missing"));
}

function logVerdict() {
  if (!logData && logTrouble && !logRetries) return { tone: "warn", icon: "alarm", title: t("기록을 불러오지 못했습니다"), detail: logTrouble };
  // When a computer wakes up, the old answer is still here and a new one is on its way.
  if (!logData || (isLogOld() && !logTrouble)) return { tone: "todo", icon: "wait", title: t("기록을 읽고 있습니다"), detail: t("잠시만 기다리세요.") };
  if (isLogOld()) return { tone: "warn", icon: "away", title: t("지금 어떤지 알 수 없습니다"), detail: logStale(logData.now) };
  const { host } = logChoice;
  const here = logData.events.filter((event) => !host || event.host === host);
  const [urgent, watch, known] = Object.keys(LOG_BOXES).map((box) => here.filter((event) => logBox(event) === box));
  const open = watch.filter((event) => !event.over);
  const newest = (events) => events.sort((a, b) => logWhen(b) - logWhen(a))[0];
  const say = (text) => (host ? `${serverName(host)}: ${text}` : text);
  if (urgent.length) return { tone: "bad", icon: "alarm", title: say(t`기록에서 찾은 확인할 일이 ${urgent.length}가지 있습니다`), newest: newest(urgent) };
  if (!logData.ready) return { tone: "todo", icon: "wait", title: t("기록을 읽고 있습니다"), detail: t("처음에는 조금 걸립니다. 찾는 대로 아래에 보여 드립니다.") };
  if (isLogSilent(logData)) return { tone: "warn", icon: "away", title: t("기록을 읽을 수 없습니다"), detail: t("그래서 서버에 무슨 일이 있었는지 알 수 없습니다. 이유는 아래에 있습니다.") };
  if (open.length) return { tone: "warn", icon: "eye", title: say(t`기록에 급한 일은 없고, 지켜볼 일이 ${watch.length}가지 있습니다`), newest: newest(open) };
  const found = watch.length ? t`문제가 ${watch.length}가지 있었지만 모두 해결되었습니다.` : known.length ? t`알아 둘 일만 ${known.length}가지 있습니다.` : "";
  // Green is for what was read completely.
  if (logUnread(logData).length) return { tone: "todo", icon: "note", title: say(t("읽은 기록에는 확인할 일이 없습니다")), detail: found };
  const calm = isLogShort() ? t`${logClock(logData.since)}부터 지금까지 기록에서 찾은 확인할 일이 없습니다` : t`${LOG_SPANS[logData.hours]} 동안 기록에서 찾은 확인할 일이 없습니다`;
  // Nor is it for a cluster in which something is wrong now that no log speaks of.
  const [tone, icon] = logProblems.length ? ["todo", "note"] : ["ok", "check"];
  return { tone, icon, title: say(watch.length ? t("기록에서 찾은 확인할 일이 지금은 없습니다") : calm), detail: found || t("서버의 기록에 알릴 만한 일이 없었습니다.") };
}

// What makes the sentence less certain, and what it leaves out.
function logDoubts(newest) {
  if (!logData || isLogOld()) return [];
  const { ready, events, now } = logData;
  const elsewhere = logChoice.host ? events.filter((event) => event.host !== logChoice.host && logBox(event) === "now").length : 0;
  return [
    logTrouble && logStale(now),
    newest && !ready && t("아직 기록을 읽는 중이라 더 있을 수 있습니다."),
    ready && !isLogSilent(logData) && logUnread(logData).length > 0 && t("다 읽지 못한 기록이 있습니다. 이유는 화면 맨 아래에 있습니다."),
    elsewhere > 0 && t`다른 서버에 지금 확인할 일이 ${elsewhere}가지 있습니다.`
  ].filter(Boolean);
}

// A click has to show that it did something, also when the answer takes a while.
const logRetryButton = (id) => `<button class="ghost-action log-retry" id="${id}" type="button" data-log-retry${logRetries ? ' aria-disabled="true"' : ""}>${logRetries ? `${logIcon("wait")}${t("불러오는 중")}` : t("다시 시도")}</button>`;

function drawLogTop() {
  const { tone, icon, title, detail, newest } = logVerdict();
  element("logTop").dataset.tone = tone;
  // The newest of what matters most stands here by its name, and leads to its row in the list.
  put("logVerdict", `
    <span class="log-badge ${icon}">${logIcon(icon)}</span>
    <div>
      <h2>${escapeHtml(title)}</h2>
      ${newest ? `<button class="log-newest" id="logNewest" type="button" data-log-show="${escapeHtml(newest.id)}"><span>${escapeHtml(logSay(newest, "title"))}</span><small aria-live="off">${escapeHtml(serverName(newest.host))} · ${logTime(logWhen(newest))}</small></button>` : detail ? `<p>${escapeHtml(detail)}</p>` : ""}
      ${logDoubts(newest).map((doubt) => `<small class="log-doubt">${escapeHtml(doubt)}</small>`).join("")}
    </div>
    ${logTrouble ? logRetryButton("logRetry") : ""}`);
  drawLogNow();
  drawLogWhose();
  const isKnown = logData && (logData.events.length > 0 || (logData.ready && !isLogSilent(logData)));
  put("logBoxes", Object.entries(LOG_BOXES).map(([box, [boxTone, boxIcon, name, note]]) => {
    const here = (logData?.events || []).filter((event) => logBox(event) === box && (!logChoice.host || event.host === logChoice.host));
    const count = here.filter((event) => fitsInLog(event, "box")).length;
    return `
      <button class="log-box${count ? "" : " none"}" id="logBox-${box}" type="button" data-log-box="${box}" data-tone="${boxTone}" aria-pressed="${logChoice.box === box}">
        <span>${logIcon(boxIcon)}${name}</span><strong>${isKnown ? Charts.format(count, "count") : "–"}</strong>${count < here.length ? `<small class="part">${t`전체 ${here.length}가지 중`}</small>` : `<small>${note}</small>`}
      </button>`;
  }).join(""));
}

// The alarms know more than the logs: a server that is off writes nothing. What stands in the list below is not said twice.
function drawLogNow() {
  const told = new Set((logData?.events || []).map(({ facts }) => facts?.title));
  const problems = !logData || isLogOld() ? [] : logProblems.filter((row) => !told.has(row.title));
  const count = problems.length;
  const names = problems.map((row) => fromServer(row.title)).filter(Boolean);
  put("logNow", !count ? "" : careRow({
    tone: "bad", title: t`지금 해결되지 않은 문제가 ${count}가지 더 있습니다`, go: ["view:overview:alerts", t("문제 보기")],
    detail: names.length > 3 ? t`${names.slice(0, 3).join(", ").slice(0, 240)} 외 ${names.length - 3}가지` : names.join(", ").slice(0, 240)
  }));
}

// Whose logs these are. Most of what happens to a server is only in its own.
function drawLogWhose() {
  const { ready, servers, host } = logData || {};
  if (!ready || !Array.isArray(servers) || isLogSilent(logData)) {
    put("logWhose", "");
    return;
  }
  const senders = servers.filter((name) => name !== host).length;
  const missing = onWindows() ? 0 : allServers().length - servers.length;
  const whose = senders ? t`이 서버와, 기록을 보내 주는 서버 ${senders}대의 기록입니다.` : t("이 서버 한 대의 기록입니다.");
  const gain = missing > 0 ? (senders ? t("나머지 서버도 기록을 보내면 그곳의 메모리 부족, 디스크 오류, GPU 오류까지 여기에 나옵니다. 방법은 설명서(README)의 '로그'에 있습니다.")
    : t("다른 서버가 기록을 보내면 그곳의 메모리 부족, 디스크 오류, GPU 오류까지 여기에 나옵니다. 방법은 설명서(README)의 '로그'에 있습니다.")) : "";
  put("logWhose", `<p>${whose}${gain ? ` ${gain}` : ""}</p>`);
}

// Which graph of the single servers says most about it.
function logMetric({ kind, facts }) {
  const title = String(facts?.title || "");
  if (kind === "problem") return /GPU/.test(title) && /온도|과열|°C/.test(title) ? "gpu_temp" : "";
  return { out_of_memory: "memory", gpu_error: "gpu" }[kind] || "";
}

// --- when it happened: 48 columns, coloured by the worst in each ------------------------------

const logStart = () => logData.now - logData.hours * 3600;
const logStep = () => (logData.hours * 3600) / logData.strip.length;
const logColumnOf = (time) => Math.min(Math.floor((time - logStart()) / logStep()), logData.strip.length - 1);
// The server keeps less than what was asked for, or was not read further back.
const isLogShort = () => logData.ready && logData.since > logStart() + logStep();
const logSpanText = (from, to) => `${logClock(from)} – ${logDay(from) === logDay(to) ? Charts.clock(to) : logClock(to)}`;

function isLogColumnPicked(index) {
  const middle = logStart() + (index + 0.5) * logStep();
  return middle > logChoice.from && middle < logChoice.to;
}

// How much there was in each column. The server counted everything, also what was too much to send. What is chosen is counted here.
function countLogColumns() {
  if (!["box", "topic", "host", "words"].some((name) => logChoice[name])) return logData.strip;
  const columns = logData.strip.map(() => [0, 0, 0]);
  logData.events.filter((event) => fitsInLog(event, "to")).forEach((event) => {
    new Set(logTimes.get(event).map(logColumnOf)).forEach((column) => { if (columns[column]) columns[column][LOG_LEVELS.indexOf(event.level)] += 1; });
  });
  return columns;
}

function logColumnRows(index) {
  return Object.values(LOG_BOXES).map(([tone, , name], place) => ({ name, count: logColumns[index]?.[place] || 0, color: `var(--${tone === "todo" ? "info" : tone})` }))
    .filter((row) => row.count).map((row) => ({ ...row, value: String(row.count) }));
}

const isLogColumnUnread = (index) => logStart() + (index + 1) * logStep() <= logData.since;

function drawLogStrip() {
  const strip = element("logStrip");
  logColumns = countLogColumns();
  const columns = logColumns.map(([bad, warn, info]) => ({ count: bad + warn + info, worst: bad ? "bad" : warn ? "warn" : info ? "info" : "" }));
  const most = Math.max(...columns.map((column) => column.count), 4);
  while (strip.children.length < columns.length) strip.append(document.createElement("i"));
  columns.forEach(({ count, worst }, index) => {
    const bar = strip.children[index];
    bar.className = worst;
    bar.classList.toggle("unread", isLogColumnUnread(index));
    bar.classList.toggle("picked", isLogColumnPicked(index));
    bar.style.setProperty("--tall", count ? (0.2 + 0.8 * Math.sqrt(count / most)).toFixed(3) : 0);
  });
  strip.classList.toggle("picking", !!logChoice.to);
  const picked = columns.findIndex((_, index) => isLogColumnPicked(index));
  strip.setAttribute("aria-valuemax", String(columns.length));
  strip.setAttribute("aria-valuenow", String(picked < 0 ? columns.length : picked));
  strip.setAttribute("aria-valuetext", picked < 0 ? t("전체 시간") : [logSpanText(logChoice.from, logChoice.to), ...logColumnRows(picked).map((row) => `${row.name} ${row.value}`)].join(", "));
  put("logTicks", logTicks().join(""));
  put("logSince", isLogShort() ? escapeHtml(t`${logClock(logData.since)}부터의 기록만 있습니다.`) : "");
}

// Whole hours or days, and "now" at the end, unless it is long ago. What would lie on the edge or on another one is left out.
function logTicks() {
  const [start, span] = [logStart(), logData.hours * 3600];
  const step = { 1: 900, 6: 3600, 24: 10800, 168: 86400 }[logData.hours];
  const midnight = new Date(start * 1000).setHours(0, 0, 0, 0) / 1000;
  const ticks = [`<span class="now">${isLogOld() ? logClock(logData.now) : t("지금")}</span>`];
  for (let index = 1; midnight + index * step < start + span; index += 1) {
    const tick = midnight + index * step;
    const part = (tick - start) / span;
    if (part < 0.03 || part > 0.92) continue;
    const isMidnight = (index * step) % 86400 === 0;
    // A phone has room for every second hour that is shown here, and for none close to "now".
    const isSpare = (logData.hours === 24 && index % 2) || part > 0.84;
    ticks.push(`<span class="${isMidnight ? "day" : ""}${isSpare ? " spare" : ""}" style="left:${(part * 100).toFixed(2)}%">${Charts.clock(tick, isMidnight ? 4 * 86400 : 0)}</span>`);
  }
  return ticks;
}

function chooseLogTime(first, last = first) {
  const end = Math.max(first, last) + 1;
  // What happens this very moment belongs to the last column as well.
  Object.assign(logChoice, { from: logStart() + Math.min(first, last) * logStep(), to: logStart() + end * logStep() + (end === logData.strip.length ? 1 : 0) });
  drawLogs();
}

function forgetLogTime() {
  Object.assign(logChoice, { from: 0, to: 0 });
  drawLogs();
}

function logColumnAt({ clientX }) {
  const { left, width } = element("logStrip").getBoundingClientRect();
  return Math.min(Math.max(Math.floor(((clientX - left) / width) * logData.strip.length), 0), logData.strip.length - 1);
}

// A finger is wider than a column, so the closest one with something in it is meant. The same again shows everything.
function tapLogColumn(index, isMouse) {
  const column = (isMouse ? [0] : [0, 1, -1, 2, -2, 3, -3]).map((away) => index + away).find((near) => logColumnRows(near).length);
  if (logChoice.to && (column === undefined || isLogColumnPicked(column))) forgetLogTime();
  else if (column !== undefined) chooseLogTime(column);
}

element("logStrip").addEventListener("pointerdown", (event) => {
  if (!logData || event.button) return;
  element("logStrip").setPointerCapture(event.pointerId);
  logGrip = { x: event.clientX, y: event.clientY, from: logColumnAt(event), to: logColumnAt(event), moved: false, before: { from: logChoice.from, to: logChoice.to } };
});
element("logStrip").addEventListener("pointermove", (event) => {
  if (!logData) return;
  const column = logColumnAt(event);
  // A finger that scrolls the page also moves a little to the side. Only one that goes along the strip chooses something.
  const along = logGrip && Math.abs(event.clientX - logGrip.x);
  if (logGrip && column !== logGrip.to && (logGrip.moved || (along >= 8 && along > Math.abs(event.clientY - logGrip.y)))) {
    Object.assign(logGrip, { to: column, moved: true });
    chooseLogTime(logGrip.from, column);
  }
  if (event.pointerType !== "mouse") return;
  const from = logStart() + column * logStep();
  const rows = logColumnRows(column);
  Charts.showTip(event.clientX, event.clientY, logSpanText(from, from + logStep()), rows.length ? rows : [{ name: isLogColumnUnread(column) ? t("이때의 기록은 없습니다.") : t("아무 일도 없었습니다."), value: "" }]);
});
element("logStrip").addEventListener("pointerup", ({ pointerType }) => {
  if (logGrip && !logGrip.moved) tapLogColumn(logGrip.from, pointerType === "mouse");
  logGrip = null;
});
// The browser scrolls the page with this finger after all.
element("logStrip").addEventListener("pointercancel", () => {
  if (logGrip?.moved) {
    Object.assign(logChoice, logGrip.before);
    drawLogs();
  }
  logGrip = null;
});
element("logStrip").addEventListener("pointerleave", () => Charts.hideTip());
element("logStrip").addEventListener("keydown", (event) => {
  if (!logData) return;
  if (event.key === "Escape" && logChoice.to) forgetLogTime();
  const way = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
  if (!way) return;
  event.preventDefault();
  let column = logChoice.to ? Math.round((logChoice.from - logStart()) / logStep()) + way : way < 0 ? logData.strip.length - 1 : 0;
  while (logData.strip[column] && !logColumnRows(column).length) column += way;
  if (logData.strip[column]) chooseLogTime(column);
});

// --- choices ----------------------------------------------------------------------------------

function drawLogChoices() {
  const { events } = logData;
  const fits = events.filter((event) => fitsInLog(event, "topic"));
  const topics = Object.keys(LOG_TOPICS).filter((topic) => topic === logChoice.topic || events.some((event) => event.topic === topic));
  const topicButton = (topic, sign, name, count) => `<button class="log-chip" id="logTopic-${topic}" type="button" data-log-topic="${topic}" aria-pressed="${logChoice.topic === topic}" ${count || logChoice.topic === topic ? "" : "disabled"}>${sign}${name}<small>${count}</small></button>`;
  put("logTopics", topicButton("", "", t("전체"), fits.length) + topics.map((topic) => topicButton(topic, logIcon(LOG_TOPICS[topic][0]), LOG_TOPICS[topic][1], fits.filter((event) => event.topic === topic).length)).join(""));
  const hosts = [...new Set([...events.map((event) => event.host), logChoice.host].filter(Boolean))].sort((a, b) => a.localeCompare(b, LOCALE, { numeric: true }));
  put("logHost", [`<option value="">${t("모든 서버")}</option>`, ...hosts.map((host) => `<option value="${escapeHtml(host)}">${escapeHtml(serverName(host))}</option>`)].join(""));
  element("logHost").value = logChoice.host;
  element("logHost").hidden = hosts.length < 2;
}

document.querySelector('[data-view-panel="logs"]').addEventListener("click", ({ target }) => {
  const button = target.closest("button");
  if (!button) return;
  const { logTab: tab, logHours: hours, logBox: box, logTopic: topic, logShow: show, logFold: fold } = button.dataset;
  if (tab) chooseLogTab(tab);
  if (hours) chooseLogHours(Number(hours));
  if (box) chooseInLog("box", logChoice.box === box ? "" : box);
  if (topic !== undefined) chooseInLog("topic", topic);
  if (show) showInLog(show);
  if (fold) turnInLog(fold, button);
  if (button.dataset.logReport) openIncident(button.dataset.logReport);
  if (button.dataset.logThen) {
    const event = logData?.events.find((item) => item.id === button.dataset.logThen);
    if (event) showMoment(event.kind === "problem" ? event.first : event.last, `${serverName(event.host)}: ${logSay(event, "title")}`, logMetric(event));
  }
  if (button.matches(".log-head")) turnInLog(button.parentElement.dataset.key, button);
  if (button.matches("[data-log-retry]") && !logRetries) {
    logRetries = true;
    drawLogs();
    loadLogs();
  }
  if (button.matches("[data-log-all]")) {
    forgetLogChoice();
    drawLogs();
    // This button is gone now. The keyboard goes on at the choices.
    element("logTopic-")?.focus({ preventScroll: true });
  }
});
element("logHost").addEventListener("change", ({ target }) => chooseInLog("host", target.value));
element("logSearch").addEventListener("input", ({ target }) => chooseInLog("words", target.value.trim()));

function chooseLogTab(tab) {
  logTab = tab;
  logTrouble = "";
  openLogs();
}

function chooseLogHours(hours) {
  logHours = hours;
  localStorage.setItem("logHours", String(hours));
  Object.assign(logChoice, { from: 0, to: 0 });
  openLogs();
}

const logScroll = () => ({ behavior: Charts.motion.paused ? "auto" : "smooth", block: "start" });

function chooseInLog(name, value) {
  logChoice[name] = value;
  drawLogs();
  // On a phone the list lies further down, and a click that seems to do nothing is confusing.
  const choices = element("logChoices");
  if (name === "box" && value && choices.getBoundingClientRect().top > window.innerHeight * 0.6) choices.scrollIntoView(logScroll());
}

function turnInLog(key, button) {
  const before = button.getBoundingClientRect().top;
  if (!logOpened.delete(key)) logOpened.add(key);
  drawLogList();
  // The button at the end of a long fold goes away with it. Then the first one takes its place, for the eyes and for the keyboard.
  const stays = button.isConnected ? button : [...element("logList").querySelectorAll("[data-log-fold]")].find((item) => item.dataset.logFold === key);
  stays.focus({ preventScroll: true });
  window.scrollBy({ top: stays.getBoundingClientRect().top - before, behavior: "instant" });
}

function showInLog(id) {
  logOpened.add(id);
  // It is of the chosen server, but the other choices may hide it.
  if (!logData.events.some((event) => event.id === id && fitsInLog(event))) forgetLogChoice({ host: logChoice.host });
  drawLogs();
  const row = [...element("logList").children].find((item) => item.dataset.key === id);
  row?.scrollIntoView(logScroll());
  row?.firstElementChild.focus({ preventScroll: true });
}

// --- the list ---------------------------------------------------------------------------------

function drawLogList() {
  const shown = logData.events.filter((event) => fitsInLog(event));
  const urgent = shown.filter((event) => logBox(event) === "now").sort((a, b) => logWhen(b) - logWhen(a));
  const days = groupLog(shown.filter((event) => logBox(event) !== "now"), (event) => logDay(event.last));
  arrangeLog(element("logList"), [
    ...(urgent.length ? logSection(LOG_BOXES.now[2], urgent, 3) : []),
    ...[...days].flatMap(([day, events]) => logSection(day, events, 2)),
    ...(shown.length ? [] : [logNothing()])
  ]);
  const { from, to } = logChoice;
  put("logResult", isLogChosen()
    ? `<span>${escapeHtml(to ? t`${logSpanText(from, to)}에 있었던 일 ${shown.length}가지` : t`고른 조건에 맞는 일 ${shown.length}가지`)}</span>${logAllButton("logAll")}`
    : "");
  showLogTimes();
}

const logPiece = (key, name, html) => ({ key, draw: (item) => { item.className = name; writeLog(item, html); } });
const logRow = (event) => ({ key: event.id, draw: (item) => drawLogRow(item, event) });
const logAllButton = (id) => `<button class="log-link" id="${id}" type="button" data-log-all>${t("모두 보기")}</button>`;

// It stays the same button, open or closed. So the keyboard stays on it, and the next key reaches the first row that came.
const logFold = (key, fold, text) => ({
  key,
  draw: (item) => {
    if (!item.firstChild) {
      item.className = "log-fold";
      item.innerHTML = '<button class="log-link" type="button"></button>';
    }
    const button = item.firstChild;
    button.dataset.logFold = fold;
    button.setAttribute("aria-expanded", String(logOpened.has(fold)));
    if (button.textContent !== text) button.textContent = text;
  }
});

function logNothing() {
  // The strip counts what was too much to send as well.
  const left = logChoice.to && logLeftOut();
  if (isLogChosen()) return logPiece("nothing", "empty-state", `<strong>${t("고른 조건에 맞는 일이 없습니다")}</strong>${left ? `<span>${escapeHtml(left)}</span>` : ""}${logAllButton("logNothingAll")}`);
  return logPiece("nothing", "empty-state", `<strong>${logData.ready ? t("아직 알려 드릴 일이 없습니다") : t("찾는 중입니다")}</strong><span>${t("서버에서 무슨 일이 생기면 여기에 쉬운 말로 나옵니다.")}</span>`);
}

// What matters comes first in every section. What is only good to know follows, and most of it waits in a fold until somebody
// looks for something.
function logSection(title, events, first) {
  const kindOf = (event) => `${event.kind} ${logSay(event, "icon")}`;
  const alike = (count) => t`이런 일 ${count}가지 더 보기`;
  const known = events.filter((event) => logBox(event) === "know");
  const matters = events.filter((event) => logBox(event) !== "know");
  return [
    logPiece(`section ${title}`, "log-day", `<h3>${escapeHtml(title)}</h3><span>${events.length}</span>`),
    ...foldLog(title, matters, kindOf, first, alike),
    ...(matters.length && known.length ? [logPiece(`known ${title}`, "log-day less", `<h4>${LOG_BOXES.know[2]}</h4><span>${known.length}</span>`)] : []),
    ...(isLogChosen() ? foldLog(`known ${title}`, known, kindOf, first, alike) : foldLog(`known ${title}`, known, () => "all", 3, (count) => t`알아 둘 일 ${count}가지 더 보기`))
  ];
}

// Hundreds of addresses can try to sign in on one day. The first of what is alike stand for all of them, and an opened row
// stays where it is when it is not among the first any more.
function foldLog(section, events, kindOf, first, say) {
  if (logChoice.words) return events.map(logRow);
  const groups = groupLog(events, kindOf);
  return events.flatMap((event) => {
    const group = groups.get(kindOf(event));
    const place = group.indexOf(event);
    if (group.length < first + 2 || place < first - 1) return [logRow(event)];
    const key = `fold ${section} ${kindOf(event)}`;
    const open = logOpened.has(key);
    if (place >= first) return !open && logOpened.has(event.id) ? [logRow(event)] : [];
    const more = group.slice(first);
    if (!open) return [logRow(event), logFold(key, key, say(more.length))];
    // The button stays above what it opened. After many rows there is a second one, so that nobody has to go all the way back.
    return [logRow(event), logFold(key, key, t("접기")), ...more.map(logRow), ...(more.length > 5 ? [logFold(`${key} end`, key, t("접기"))] : [])];
  });
}

function isMarkedIn(box) {
  const { isCollapsed, anchorNode } = getSelection();
  return !isCollapsed && box.contains(anchorNode);
}

// Only what is different is written, and what somebody is marking to copy it is left alone. To ask for that is slow, so nobody asks about new rows.
const staysInLog = (box, html) => written.get(box) === html || (written.has(box) && isMarkedIn(box));

function writeLog(box, html) {
  if (staysInLog(box, html)) return;
  // Whoever is here with the keyboard stays on the same button.
  const doors = () => [...box.querySelectorAll("a, button")];
  const place = doors().indexOf(document.activeElement);
  written.set(box, html);
  box.innerHTML = html;
  if (place >= 0) doors()[place]?.focus({ preventScroll: true });
}

// New lines come in on top of a box as well. Whoever reads further down in it keeps the line before the eyes. Another question starts at the top.
function writeLogLines(box, lines, question = "") {
  const texts = lines.map(logLine);
  if (staysInLog(box, texts.join(""))) return;
  const before = logBoxLines.get(box);
  const place = (item) => item.getBoundingClientRect().top - box.getBoundingClientRect().top;
  const read = before?.question === question && box.scrollTop > 0 ? [...box.children].findIndex((item) => place(item) + item.offsetHeight > 0) : -1;
  const away = read < 0 ? 0 : place(box.children[read]);
  writeLog(box, texts.join(""));
  logBoxLines.set(box, { texts, question });
  const again = read < 0 ? -1 : texts.indexOf(before.texts[read]);
  box.scrollTop = again < 0 ? 0 : box.scrollTop + place(box.children[again]) - away;
}

// Every piece keeps its element as long as it is there. So nothing closes, and nobody loses the keyboard, when news come in.
function arrangeLog(list, pieces, tag = "div") {
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  const before = new Map([...list.children].map((item) => [item.dataset.key, item]));
  let next = list.firstElementChild;
  pieces.forEach(({ key, draw }) => {
    const item = before.get(key) || document.createElement(tag);
    before.delete(key);
    item.dataset.key = key;
    draw(item);
    if (item === next) next = next.nextElementSibling;
    else list.insertBefore(item, next);
  });
  before.forEach((item) => item.remove());
  if (focused && focused !== document.activeElement) focused.focus({ preventScroll: true });
}

// News come in on top. Whoever reads further down keeps the line before the eyes.
function keepLogPlace(draw) {
  const list = element(logTab === "changes" ? "logChanges" : "logList");
  const top = (item) => item.getBoundingClientRect().top;
  const rows = [...list.children].filter((item) => item.matches(".log-item") && item.getBoundingClientRect().bottom > 80 && top(item) < window.innerHeight);
  const open = rows.filter((item) => item.matches(".open"));
  const seen = (open.length ? open.slice(0, 1) : top(list) < 0 ? rows : []).map((item) => [item, top(item)]);
  draw();
  // One of them may have moved to the top of the list. The one in the middle tells how far the others did.
  const moved = seen.filter(([item]) => item.isConnected).map(([item, before]) => top(item) - before).sort((a, b) => a - b);
  if (moved.length) window.scrollBy({ top: moved[Math.floor(moved.length / 2)], behavior: "instant" });
}

function drawLogRow(item, event) {
  const open = logOpened.has(event.id);
  if (!item.firstChild) {
    item.className = `log-item${logData.news.has(event.id) ? " news" : ""}`;
    item.innerHTML = '<button class="log-head" type="button"></button><div class="log-more"></div>';
  }
  item.classList.toggle("open", open);
  item.dataset.box = logBox(event);
  item.dataset.tone = logTone(event);
  const [head, more] = item.children;
  const note = logSay(event, "note");
  head.setAttribute("aria-expanded", String(open));
  writeLog(head, `
    <span class="log-badge">${logIcon(logSay(event, "icon"))}</span>
    <span class="log-what"><strong>${escapeHtml(logSay(event, "title"))}</strong>${note ? `<small>${escapeHtml(note)}</small>` : ""}</span>
    <span class="log-tags">
      ${event.over ? `<span class="log-over">${logIcon("check")}${t("해결됨")}</span>` : ""}
      ${logOften(event) > 1 ? `<span class="log-often">${t`${Charts.format(logOften(event), "count")}번`}</span>` : ""}
      ${onWindows() ? "" : `<span class="log-where">${escapeHtml(serverName(event.host))}</span>`}
    </span>
    ${logTime(logWhen(event))}`);
  more.hidden = !open;
  if (open) drawLogMore(more, event);
}

function drawLogMore(more, event) {
  if (!more.firstChild) more.innerHTML = '<div class="log-words"></div><dl class="log-facts"></dl><div class="log-then"></div><details class="log-raw"><summary></summary><p></p><div class="log-lines"></div></details>';
  const [words, facts, then, raw] = more.children;
  const [summary, note, lines] = raw.children;
  const count = Charts.format(event.count, "count");
  writeLog(words, [["ask", t("무슨 뜻인가요"), "means"], ["tool", t("어떻게 하나요"), "advice"]].map(([icon, title, part]) => `<section><h4>${logIcon(icon)}${title}</h4><p>${escapeHtml(logSay(event, part))}</p></section>`).join(""));
  writeLog(facts, logFacts(event).map(([name, value]) => `<div><dt>${escapeHtml(name)}</dt><dd>${escapeHtml(value)}</dd></div>`).join(""));
  writeLog(then, (hasGraphsOf(event.kind === "problem" ? event.first : event.last) ? `<button class="ghost-action" type="button" data-log-then="${escapeHtml(event.id)}">${logIcon("graph")}${t("그때의 그래프 보기")}</button>` : "")
    + (event.report && can("ops.view") ? `<button class="ghost-action" type="button" data-log-report="${escapeHtml(event.report)}">${logIcon("list")}${t("이 장애의 보고서")}</button>` : ""));
  raw.hidden = !event.lines.length;
  writeLog(summary, t`로그 원문 ${event.lines.length}줄`);
  writeLog(note, event.count > event.lines.length ? t`모두 ${count}번 가운데 가장 최근 것입니다.` : "");
  writeLogLines(lines, event.lines);
}

function logFacts(event) {
  const { kind, first, last, over, ended, host, facts } = event;
  const full = (seconds) => Charts.clock(seconds, "full");
  return [
    [t("서버"), serverName(host)],
    ...(kind === "problem" && !over ? [[t("언제부터"), full(first)]] : last - first < 1 ? [[t("언제"), full(last)]] : [[t("처음"), full(first)], [t("마지막"), full(last)]]),
    ...(ended ? [[t("해결된 때"), full(ended)]] : []),
    ...(logOften(event) > 1 ? [[t("횟수"), t`${Charts.format(logOften(event), "count")}번`]] : []),
    ...Object.entries(LOG_FACTS).filter(([name]) => facts[name] !== undefined && facts[name] !== "").map(([name, [title, say = String]]) => [title, say(facts[name], facts)])
  ];
}

const logLine = ({ time, host, source, text }) => `<div><span>${Charts.clock(time, "full")}</span><b>${host ? `${escapeHtml(serverName(host))} ` : ""}${escapeHtml(source)}</b><p>${escapeHtml(text)}</p></div>`;

// --- the end of the page: what is left --------------------------------------------------------

// The logs that D-aquila reads, by their names on Linux and Windows.
const LOG_SOURCES = [
  [/^journal/i, t("서버의 기록 보관함")], [/messages|syslog/i, t("시스템 기록 파일")], [/secure|auth/i, t("로그인 기록 파일")], [/kern/i, t("운영체제 기록 파일")],
  [/^system/i, t("Windows 시스템 기록")], [/^security/i, t("Windows 보안 기록")], [/^application/i, t("Windows 프로그램 기록")]
];

const logLeftOut = () => logData.left_out > 0 && t`너무 많아서 덜 중요한 일 ${logData.left_out}가지는 빠졌습니다. 기간을 줄이면 모두 볼 수 있습니다.`;

function drawLogEnd() {
  const { harmless, ordinary } = logData;
  const help = onWindows() ? t("그래서 빠진 일이 있을 수 있습니다. D-aquila를 관리자 권한으로 실행하면 대개 읽을 수 있습니다.") : t("그래서 빠진 일이 있을 수 있습니다. D-aquila를 설치한 사람에게 이 줄을 보여 주세요.");
  const unread = logUnread(logData);
  put("logSources", !unread.length ? "" : careRow({
    tone: "warn",
    title: t`다 읽지 못한 기록: ${unread.map(({ name }) => wordFor(LOG_SOURCES, name) || name).join(", ")}`,
    detail: `${help} (${unread.map(({ name, detail }) => [name, detail].filter(Boolean).join(": ")).join(", ")})`
  }));
  put("logNotes", [
    logLeftOut(),
    harmless > 0 && t`서버가 늘 남기는 뜻 없는 경고 ${harmless}개는 빼고 보여 드렸습니다.`
  ].filter(Boolean).map((note) => `<p>${escapeHtml(note)}</p>`).join(""));
  const { host, words } = logChoice;
  const lines = ordinary.lines.filter((line) => (!host || line.host === host) && (!words || hasLogWords(`${line.host} ${line.source} ${line.text}`.toLowerCase())));
  element("logOrdinary").hidden = !ordinary.lines.length;
  setText("#logOrdinaryCount", t`${lines.length}줄`);
  if (element("logOrdinary").open) writeLogLines(element("logOrdinaryLines"), onWindows() ? lines.map((line) => ({ ...line, host: "" })) : lines, `${host}\n${words}`);
}

element("logOrdinary").addEventListener("toggle", () => {
  if (logData) drawLogEnd();
});

// --- the change log: who did what in D-aquila -------------------------------------------------

// The names in the record are short codes, also those of earlier versions.
const AUDIT_NAMES = {
  "auth.login": t("로그인", "name"), "auth.logout": t("로그아웃", "name"),
  "job.submit": t("작업 제출", "feature"), "job.cancel": t("작업 취소"), "job.hold": t("작업 보류"), "job.release": t("작업 보류 해제"), "job.requeue": t("작업을 처음부터 다시 실행"),
  "jupyter.start": t("Jupyter 실행"), "file.move": t("파일 옮기기"), "file.delete": t("파일 지우기"),
  "approval.request": t("승인 요청"), "approval.decision": t("승인 또는 반려"), "approval.submit": t("승인된 작업 제출"), "approval.auto_submit": t("승인된 작업 제출"),
  "policy.update": t("작업 규칙 바꾸기"), "template.save": t("작업 템플릿 저장"), "template.delete": t("작업 템플릿 지우기"),
  "prometheus.update": t("지켜볼 서버 바꾸기"), "prometheus.follow": t("지켜볼 서버가 저절로 바뀜"), "storage.forget": t("저장소 지우기"), "disks.empty": t("디스크 자리 비워 두기"), "programs.forget": t("쓰지 않는 프로그램 빼기"), "storage.array.add": t("저장소 장비 더하기"), "storage.array.remove": t("저장소 장비 빼기"), "prometheus.address": t("Prometheus 주소 바꾸기"), "prometheus.test": t("Prometheus 연결 시험"), "prometheus.apply": t("Prometheus에 설정 반영"),
  "ondemand.update": t("Open OnDemand 주소 바꾸기"), "site.update": t("클러스터 이름과 위치 바꾸기"), "facility.update": t("전산실 배치 바꾸기"), "racks.arrange": t("랙 배치와 서버 이름 바꾸기"), "servers.name": t("서버 이름 바꾸기"),
  "clusters.add": t("클러스터 추가"), "clusters.code": t("클러스터의 새 코드 만들기"), "clusters.change": t("클러스터의 이름과 알림 바꾸기"), "clusters.remove": t("클러스터 지우기"),
  "clusters.connect": t("중앙에 연결"), "clusters.page": t("중앙에 알리는 화면 주소 바꾸기"), "clusters.disconnect": t("중앙과 연결 끊기"),
  "access.update": t("사람과 권한 바꾸기"), "alerts.update": t("장애 알림 바꾸기"), "alerts.test": t("시험 알림 보내기"),
  "alerts.take": t("장애를 맡음"), "alerts.release": t("장애 맡기를 취소함"), "alerts.pause": t("알림 잠시 멈추기"), "alerts.resume": t("알림 다시 보내기"),
  "admin.check": t("점검 켜고 끄기"), "admin.version": t("맞는 버전 정하기"), "admin.warranty": t("장비 보증 바꾸기"), "admin.lifecycle.update": t("점검, 버전, 보증 바꾸기"),
  "report.settings": t("리포트의 표지와 메일 바꾸기"), "report.note": t("리포트에 의견 쓰기"), "report.incident": t("장애 보고서 쓰기"), "report.test": t("리포트를 시험으로 보내기"),
  "backup.make": t("사본 만들기"), "backup.download": t("사본 내려받기"), "backup.restore": t("사본으로 되살리기")
};
const AUDIT_ICONS = [[/^auth/, "person"], [/^(job|jupyter|approval|template|policy)/, "list"], [/^(file|storage|backup)/, "disk"], [/^(prometheus|ondemand)/, "graph"], [/^(racks|site|facility|servers|clusters)/, "server"], [/^access/, "key"], [/^alerts/, "alarm"]];

function takeLogChanges({ audit }) {
  const entries = audit.filter((entry) => Date.parse(entry.time)).map((entry) => ({ ...entry, key: JSON.stringify([entry.time, entry.user, entry.action, entry.status]) }));
  differLogKeys(entries, "key"); // The record knows whole seconds only.
  logChanges = { entries, arrived: logNow() };
}

function auditRow({ key, action, user, status, time, detail }) {
  const refused = status === "ok" ? "" : status === "denied" ? t("거절됨") : t("실패");
  // The server does not write down a name that it does not know, because people type their password there by mistake.
  // What the alarms are about has the words of the server, and "" is everything.
  const about = /^alerts\.(take|release|pause|resume)$/.test(action) ? [fromServer(String(detail?.name || "")) || (/(pause|resume)$/.test(action) ? t("모든 서버와 장비") : ""), detail?.until && t`${formatWhen(detail.until)}까지 멈춤`, detail?.why] : [detail?.name];
  const who = user === "(unknown)" ? t("모르는 이름") : user === "system" ? "D-aquila" : user;
  return {
    key,
    draw: (item) => {
      item.className = "log-item";
      item.dataset.tone = refused ? "warn" : "todo";
      writeLog(item, `
        <div class="log-head">
          <span class="log-badge">${logIcon(wordFor(AUDIT_ICONS, action) || "tool")}</span>
          <span class="log-what"><strong>${escapeHtml(AUDIT_NAMES[action] || action || "-")}</strong><small>${escapeHtml([who, logFrom(action === "auth.login" && detail?.from), ...about].filter(Boolean).join(" · "))}</small></span>
          <span class="log-tags">${refused ? `<span class="log-often">${refused}</span>` : ""}</span>
          ${logTime(Date.parse(time) / 1000)}
        </div>`);
    }
  };
}

function drawLogChanges() {
  const { entries = [], arrived } = logChanges || {};
  put("logChangesNote", !logTrouble ? "" : careRow({
    tone: "warn",
    title: logChanges ? t("새 기록이 오지 않습니다") : t("기록을 불러오지 못했습니다"),
    detail: logChanges ? logStale(arrived) : logTrouble,
    after: logRetryButton("logChangesRetry")
  }));
  const [title, detail] = logChanges ? [t("아직 기록이 없습니다"), t("로그인하거나 설정을 바꾸면 여기에 적힙니다.")] : [t("기록을 읽고 있습니다"), t("잠시만 기다리세요.")];
  const nothing = logPiece("nothing", "empty-state", `<strong>${title}</strong><span>${detail}</span>`);
  arrangeLog(element("logChanges"), [
    ...[...groupLog(entries, (entry) => logDay(Date.parse(entry.time) / 1000))].flatMap(([day, rows]) => [logPiece(`day ${day}`, "log-day", `<h3>${escapeHtml(day)}</h3>`), ...rows.map(auditRow)]),
    ...(entries.length || (logTrouble && !logRetries && !logChanges) ? [] : [nothing])
  ]);
  showLogTimes();
}
