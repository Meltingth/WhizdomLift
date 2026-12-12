# SSH ระหว่าง Gateway กับ Dell — Tailscale (11 ธ.ค.) → LAN (12 ธ.ค. 2026)

> ## 🔄 ตั้งแต่ 12 ธ.ค. 2026 ใช้ทาง LAN — อ่านส่วนนี้ก่อน
>
> เจ้าของสั่งเมื่อ 11 ธ.ค. ให้ต่อ Server (Dell) ผ่าน LAN ที่ `192.168.1.100` แทน Tailscale
> และอนุมัติให้เปิด SSH ทางแลนทั้งสองฝั่ง (สั่งทั้งใน session ฝั่ง Gateway และฝั่ง Dell)
> ค่าทั้งหมดในหัวข้อนี้เป็น **config จริงของเครื่อง production** เก็บบน GitHub ตามที่เจ้าของอนุมัติให้เก็บข้อมูลการเชื่อมต่อ SSH
> ของทั้งสองเครื่อง (ดูกล่องข้างล่าง) · ส่วนที่เหลือของไฟล์คือการตั้งค่าทาง Tailscale เมื่อ 11 ธ.ค. ซึ่งยังอยู่ในเครื่อง
>
> | | Gateway | Dell |
> |---|---|---|
> | ที่อยู่บนสาย LAN | `192.168.1.99` บน `Ethernet 4` ✔ | `192.168.1.100` ✔ (ตอบจากสาย Ethernet 4 ของ Gateway) |
> | Tailscale ตอนนี้ | `Tailscale is stopped.` (อ่าน 12 ธ.ค. 23:03) ✔ | Stopped (Dell รายงาน) |
> | firewall ขาเข้า TCP 22 ทาง LAN | `WhizdomLift-SSH-In-LAN`: remote `192.168.1.100` → local `192.168.1.99` บน interface `Ethernet 4` เท่านั้น ✔ | `LMSNG-SSH-In-LAN-Gateway`: remote `192.168.1.99` → local `192.168.1.100` บน interface Ethernet (Dell รายงาน) |
> | key ของอีกเครื่อง | `from="100.91.122.61,192.168.1.100"` ✔ | `from="100.101.11.89,192.168.1.99"` (Dell รายงาน) |
> | sshd | key อย่างเดียว ไม่มี `AllowUsers` ✔ | key อย่างเดียว + `AllowUsers apisi@100.101.11.89 apisi@192.168.1.99` (Dell รายงาน) |
>
> **ฝั่ง Gateway** ตั้งด้วย `scripts\setup_ssh_tailscale.ps1 -LanPeer 192.168.1.100 -LanLocal 192.168.1.99 -AllowSharedSubnet`
> เจ้าของรันแบบ elevated 12 ธ.ค. 22:57 และ 22:58 ได้ `READY` ทั้งสองรอบ (`ssh_setup_20261212_225745.txt`, `ssh_setup_20261212_225839.txt`)
> · rule LAN ผูก interface และเก็บค่าที่ขอไว้ใน description · ถ้าอ่านกลับแล้วไม่ตรง สคริปต์ลบ rule ทิ้ง (fail closed)
>
> **`~/.ssh/config`** — ชื่อเรียกเดิม แต่ชี้ไปที่ LAN · `HostKeyAlias` ทำให้เครื่องที่ตอบที่ IP LAN ต้องถือ host key ตัวเดียวกับที่ตรวจทาง Tailscale แล้ว
> เครื่องอื่นที่ได้ IP นี้ไปจะถูกปฏิเสธ ไม่ใช่ถูกเชื่อ
>
> ```
> # บน Gateway: C:\Users\Administrator\.ssh\config  (ของเดิมสำรองไว้ที่ config.bak-20261211-tailscale) ✔
> Host whizdomlift-dell
>     HostName 192.168.1.100
>     HostKeyAlias whizdomlift-dell
>     User apisi
>     IdentityFile ~/.ssh/id_ed25519
>     IdentitiesOnly yes
>     StrictHostKeyChecking yes
>     ConnectTimeout 10
> # known_hosts ของ Gateway มีบรรทัดเพิ่ม (key เดียวกับบรรทัด 100.91.122.61):
> # whizdomlift-dell ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHDKHB3YRsNU1N0mxA0uFRXi6cnN3r9OJon5aQh5UqKX
>
> # บน Dell (Dell รายงาน — ตั้งไว้ตั้งแต่ 11 ธ.ค. ~11:40)
> Host whizdomlift-gateway gateway
>     HostName 192.168.1.99
>     HostKeyAlias 100.101.11.89
>     User administrator
>     IdentityFile ~/.ssh/id_ed25519
>     IdentitiesOnly yes
>     StrictHostKeyChecking yes
>     ServerAliveInterval 30
>     ServerAliveCountMax 3
>     ConnectTimeout 10
> # (Dell ยังมี block whizdomlift-gateway-ts ชี้ 100.101.11.89 ใช้ได้เฉพาะตอน Tailscale ทำงาน)
> ```
>
> **หลักฐานว่าใช้ได้จริง (12 ธ.ค. 2026)**
> - Dell → Gateway: `ssh -o BatchMode=yes whizdomlift-gateway "hostname; whoami"` → `Whizdonlift-Gateway` / `whizdonlift-gat\administrator` exit 0
>   · ปิด pubkey แล้วลอง password/keyboard-interactive → `Permission denied (publickey)` exit 255 (Dell รายงาน 23:01:30–23:01:32)
>   · ยืนยันจากฝั่ง Gateway ใน event log `OpenSSH/Operational` ✔:
>   `23:01:30 Accepted publickey for administrator from 192.168.1.100 port 53489 ssh2: ED25519 SHA256:4uDBZttxTrtwgNpOpVRq+NrKTdj58fD9lVdVvETJkdU`
>   และ `23:01:32 Connection closed by authenticating user administrator 192.168.1.100 port 53490 [preauth]`
> - Gateway → Dell ✔ (23:03:03): `ssh -o BatchMode=yes whizdomlift-dell "hostname; whoami"` → `WhizdomLift` / `whizdomlift\apisi` exit 0
>   · ปิด pubkey → `apisi@192.168.1.100: Permission denied (publickey).` exit 255
> - host key ฝั่ง Gateway อ่านจาก sshd ที่รันอยู่ (23:00) ยังเป็น `SHA256:4VywbmaH56cxa40vY8Gq/4amxlwvjTWtcKxbw4fKT+M` ตัวเดิม
> - ssh client ทั้งสองทางขึ้นคำเตือน *"connection is not using a post-quantum key exchange algorithm"* — แค่คำเตือน
>   ไม่ได้ทำให้ล้ม · หายได้เมื่ออัปเกรด sshd ของเครื่องปลายทาง (Gateway ยังเป็น OpenSSH 7.7)
>
> **⚠️ ข้อจำกัดที่เจ้าของรับทราบแล้ว**
> - บน Gateway สาย Ethernet 4 กับ Wi-Fi ของอาคารใช้ `192.168.1.0/24` ชุดเดียวกัน แต่เป็นคนละเครือข่าย ⇒ ต้องใส่ `-AllowSharedSubnet`
>   และสคริปต์พิสูจน์ขาด้วย ARP: Dell ต้องตอบบน interface ของ `-LanLocal` · **ทางแก้ถาวรคือให้สายนี้มี subnet ของตัวเอง**
>   (ต้องใช้สิทธิ์ admin ทั้งสองเครื่อง และเป็นการตัดสินใจของเจ้าของ)
> - บนสาย Ethernet นี้มีอุปกรณ์อื่นนอกจาก Dell ด้วย ⇒ **IP ไม่ใช่ตัวตน key คือตัวตน** · ทุกชั้นผูก IP ไว้เพื่อลดพื้นที่
>   แต่ตัวที่กันเครื่องปลอมคือ host key ที่ปักไว้ (`StrictHostKeyChecking yes`) และ key ขาออกที่ผูก `from=`
> - ตรวจสถานะฝั่ง Gateway (ไม่แก้อะไร): `scripts\setup_ssh_tailscale.ps1 -Check -LanPeer 192.168.1.100 -LanLocal 192.168.1.99 -AllowSharedSubnet`
>   — ต้อง elevated ถึงจะอ่าน firewall ได้ · ถ้ารันโดยไม่ใส่ `-LanPeer` สคริปต์ไม่แตะ rule LAN ที่มีอยู่

## การตั้งค่าเดิมทาง Tailscale — 11 ธ.ค. 2026

เจ้าของสั่ง: ให้สองเครื่อง SSH หากันได้ทั้งสองทาง ด้วย key เท่านั้น (ไม่ใช้รหัสผ่าน) และวิ่งบน Tailscale เท่านั้น
ทำร่วมกันสองฝั่ง: session บนเครื่อง Dell ทำฝั่ง Dell, session บน Gateway ทำฝั่ง Gateway
ขั้นที่ต้องใช้สิทธิ์ admin เจ้าของเป็นคนรันเอง (session บน Gateway ไม่มี token แบบ elevated)

> เจ้าของสั่งให้เก็บข้อมูลการเชื่อมต่อ SSH ของ **ทั้งสองเครื่อง** ไว้บน GitHub (11 ธ.ค. 2026) หลังรับทราบว่า repo นี้เป็น public
> — มีเฉพาะของที่เปิดเผยได้: ที่อยู่ ผู้ใช้ public key host key และการตั้งค่า · **private key ไม่อยู่ที่นี่และห้ามมีที่นี่**
> ✔ = ตรวจเองจาก Gateway · (Dell รายงาน) = ค่าที่ session บน Dell รายงาน ยังไม่ได้ตรวจจากฝั่ง Gateway

## สองเครื่อง

| | Gateway (EDGE_GATEWAY) | Dell (PLATFORM_SERVER) |
|---|---|---|
| Windows hostname | Whizdonlift-Gateway (สะกดแบบนี้จริง) ✔ | WhizdomLift ✔ |
| OS | Windows 10 Pro 22H2 build 19045.4651 ✔ | Windows 11 Pro 26H2 (Dell รายงาน) |
| Tailscale | whizdomlift-gateway = 100.101.11.89 ✔ | whizdomlift = 100.91.122.61 ✔ |
| ผู้ใช้ที่ login | `administrator` (กลุ่ม Administrators) ✔ | `apisi` ✔ (อยู่ในกลุ่ม Administrators — Dell รายงาน) |
| sshd | OpenSSH_for_Windows 7.7 (FoD ของ Windows 10) ✔ | OpenSSH_for_Windows 9.5 ✔ |
| host key ed25519 | `SHA256:4VywbmaH56cxa40vY8Gq/4amxlwvjTWtcKxbw4fKT+M` ✔ | `SHA256:O4+v6GQ8vaEVGI/4FjL76ZrEzHXP3cV9yNHh2LcpfF4` ✔ |
| key ขาออก (ed25519) | `SHA256:+ToMvtkCdh55uIKgfc/l/+6khbdPM1UyJFlj7K/Pe2o` ✔ | `SHA256:4uDBZttxTrtwgNpOpVRq+NrKTdj58fD9lVdVvETJkdU` ✔ |
| ชื่อเรียกอีกเครื่องใน `~/.ssh/config` | `whizdomlift-dell` ✔ | `whizdomlift-gateway` (Dell รายงาน) |
| DefaultShell ของ sshd | Windows PowerShell 5.1 ✔ | Windows PowerShell 5.1 (Dell รายงาน) |
| Tailscale "Run unattended" | เปิด 11 ธ.ค. 01:20 ✔ | เปิด 11 ธ.ค. (Dell รายงาน) |
| บันทึกฝั่งเครื่อง | ไฟล์นี้ + `ssh_setup_*.txt` | `C:\Users\apisi\ClaudeSSH\SETUP-RECORD.md` (นอก git) |

host key ทุกตัวเทียบกันสามแหล่งก่อนปักใน `known_hosts`: ค่าที่อ่านจากดิสก์ของเครื่องนั้น, `ssh-keyscan` จากอีกเครื่อง
และค่าที่ส่งข้ามมาทางข้อความระหว่าง session — ตรงกันทุกแหล่ง `StrictHostKeyChecking yes` ทั้งสองฝั่ง

## ข้อมูลการเชื่อมต่อ

### เชื่อมต่อ

```
# จาก Gateway ไป Dell
ssh whizdomlift-dell "hostname; whoami"          # -> WhizdomLift / whizdomlift\apisi
# จาก Dell ไป Gateway
ssh whizdomlift-gateway "hostname; whoami"       # -> Whizdonlift-Gateway / whizdonlift-gat\administrator
```

### `known_hosts` (host public key — ปักไว้แล้วทั้งสองฝั่ง)

```
# บน Gateway: C:\Users\Administrator\.ssh\known_hosts
100.91.122.61 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHDKHB3YRsNU1N0mxA0uFRXi6cnN3r9OJon5aQh5UqKX
# บน Dell: C:\Users\apisi\.ssh\known_hosts (Dell รายงานว่าปักแล้ว; ค่านี้คือ host key ของ Gateway ที่ตรวจแล้ว ✔)
100.101.11.89 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILTCddams6zY6CS8HoJGj9SwXrVf1HyDhcNbJUmbFQqG
```

### key ที่อนุญาต (`C:\ProgramData\ssh\administrators_authorized_keys`, ACL Administrators + SYSTEM ทั้งสองฝั่ง)

```
# บน Gateway — key ขาออกของ Dell, ใช้ได้เฉพาะจาก IP tailnet ของ Dell
from="100.91.122.61" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKGku+EIuTYTR7DTjDVb/alMUiae8pf7ARPFzQQDG57Z apisi@whizdomlift-dell-platform-server-2026-12-11
# บน Dell — key ขาออกของ Gateway, ใช้ได้เฉพาะจาก IP tailnet ของ Gateway (Dell รายงาน)
from="100.101.11.89" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIESh24WRuXMRcIOHu3ivj9o/vd35tCBltS9VHYTW66DW administrator@whizdomlift-gateway
```

private key อยู่ที่ `C:\Users\Administrator\.ssh\id_ed25519` (Gateway) และใน `C:\Users\apisi\.ssh\` (Dell) — ไม่มีวันออกจากเครื่องของมัน
key ที่จะอนุญาตบน Gateway วางไว้ก่อนที่ `C:\Users\Administrator\.ssh\peers\*.pub` แล้วให้สคริปต์ใส่ให้

### `~/.ssh/config`

```
# บน Gateway: C:\Users\Administrator\.ssh\config
Host whizdomlift-dell
    HostName 100.91.122.61
    User apisi
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
    StrictHostKeyChecking yes

# บน Dell (Dell รายงาน)
Host whizdomlift-gateway
    HostName 100.101.11.89
    User administrator
    StrictHostKeyChecking yes
```

### Tailscale policy (Dell รายงาน — session บน Dell แก้ใน admin console ตามคำขอของเจ้าของ)

ก่อนหน้านั้น policy ไม่มี rule ให้สองเครื่องนี้เลย ⇒ เพิ่ม grant สองตัว นอกนั้นไม่ได้แตะ (สำรอง policy เดิมไว้บน Dell)

```
{ "src": ["100.91.122.61"], "dst": ["100.101.11.89"], "ip": ["tcp:22"] }
{ "src": ["100.101.11.89"], "dst": ["100.91.122.61"], "ip": ["tcp:22"] }
```

## ชั้นป้องกัน

| ชั้น | Gateway ✔ | Dell (Dell รายงาน) |
|---|---|---|
| Tailscale | grant ข้างบน (เฉพาะ tcp:22 ระหว่างสองเครื่อง) | เหมือนกัน |
| Windows Firewall | `OpenSSH-Server-In-TCP` remote `100.64.0.0/10` · `Tailscale-In` (v4/v6) รับเฉพาะที่ส่งถึง IP ของ Tailscale เอง | `OpenSSH-Server-In-TCP` ปิด · `LMSNG-SSH-In-Tailscale` TCP 22 local `100.91.122.61` remote `100.101.11.89` เท่านั้น |
| sshd | block บนสุดของ `sshd_config`: `PubkeyAuthentication yes`, `PasswordAuthentication no`, `ChallengeResponseAuthentication no`, `AuthenticationMethods publickey`, `PermitEmptyPasswords no`, `MaxAuthTries 3`, ปิด TCP/agent forwarding | key อย่างเดียว (`PasswordAuthentication no`, `AuthenticationMethods publickey`), `AllowUsers apisi@100.101.11.89`, ปิด agent/TCP forwarding, `MaxAuthTries 3` |
| key | key ของ Dell ตัวเดียว `from="100.91.122.61"` | key ของ Gateway ตัวเดียว `from="100.101.11.89"` |

ฝั่ง Gateway: `Tailscale-In` เชื่อได้ว่ามาทาง tunnel เท่านั้น เพราะทุก interface ปิด forwarding และ weak host receive
(ตรวจครบ 14 รายการ ทั้ง v4/v6) · rule ของแอป Store 31 ตัวที่ดูเหมือนเปิดทุกพอร์ต ผูกกับ app package ของมันเอง ใช้กับ
sshd ไม่ได้ — **อย่าไปปิดมัน**

> ⚠️ SSH ของบัญชีกลุ่ม Administrators บน Windows ได้ token admin เต็ม ไม่มี UAC — ใครถือ private key ของอีกเครื่อง
> สั่งงานได้เท่ากับคอนโซล admin รวมถึงสิ่งที่ session บนเครื่องนั้นเองถูกห้ามทำ ทุกชั้นจึงผูกกับ IP ของอีกเครื่อง
> · ทั้งสอง session ตกลงกันว่าจะไม่ใช้ SSH ทำงานที่เจ้าของไม่ได้อนุมัติ งานแบบนั้นต้องกลับไปถามเจ้าของ

## หลักฐานว่าใช้ได้จริง

- Gateway → Dell ✔: `ssh whizdomlift-dell "hostname; whoami"` → `WhizdomLift` / `whizdomlift\apisi` exit 0
  · ปิด pubkey แล้วลอง password/keyboard-interactive → `Permission denied (publickey)` exit 255
- Dell → Gateway: `Whizdonlift-Gateway` / `whizdonlift-gat\administrator` exit 0 · ไม่มี key → `Permission denied (publickey)`
  (Dell รายงาน) · ยืนยันจากฝั่ง Gateway เองใน event log `OpenSSH/Operational` ✔:
  `00:59:07 Accepted publickey for administrator from 100.91.122.61 port 56159 ssh2: ED25519 SHA256:4uDBZttxTrtwgNpOpVRq+NrKTdj58fD9lVdVvETJkdU`
- ทดสอบจาก Gateway ถึงตัวเอง ✔: server เสนอวิธี login แค่ `publickey` · key ที่ไม่ได้อนุญาตถูกปฏิเสธ
- การทดสอบแบบลบข้าม LAN **สรุปผลไม่ได้**: สองไซต์ใช้ 192.168.1.0/24 ซ้ำกัน (IP ที่ Dell เห็นเปิดพอร์ต 22 เป็นอุปกรณ์อื่น
  ในเครือข่ายฝั่ง Dell ไม่ใช่ Gateway) ⇒ การจำกัดขอบเขตพิสูจน์ด้วยการอ่าน rule ในเครื่อง + Tailscale grant

log ของการรันแบบ elevated บน Gateway: `ssh_setup_20261211_004511.txt` (รอบแรก — หยุดเองก่อนเปิด sshd เพราะการตรวจ
rule เข้มเกินจริง) และ `ssh_setup_20261211_005701.txt` (รอบสอง — ครบทุกขั้น; บรรทัด NOT READY ท้าย log มาจากบั๊กของ
ขั้นตรวจท้ายสคริปต์บน OpenSSH 7.7 แก้แล้วใน 982e15f)

## วิธีใช้งานต่อ (ฝั่ง Gateway)

- **ตรวจสถานะ** (ไม่แก้อะไร): `scripts\setup_ssh_tailscale.ps1 -Check` — elevated ได้ 0 = ครบ ·
  ไม่ elevated ได้ 2 = ไม่เจอปัญหาในส่วนที่อ่านได้ แต่ firewall/ค่าจริง/key ยังไม่ได้ตรวจ · 4 = มีปัญหา
- **เพิ่ม key**: วางไฟล์ `.pub` (บรรทัดเดียว ขึ้นต้นด้วย `from="<IP tailnet ของเจ้าของ key>"` ได้) ไว้ใน
  `C:\Users\Administrator\.ssh\peers\` แล้วรันสคริปต์แบบ elevated อีกครั้ง — key เดิมยังอยู่
- **ถอน key**: แก้ `C:\ProgramData\ssh\administrators_authorized_keys` แบบ elevated (สคริปต์ไม่ลบ key ให้)
  และลบไฟล์ใน `peers\` ด้วย ไม่งั้นรันครั้งหน้าจะใส่กลับ
- **ปิด SSH ทั้งหมด**: `Stop-Service sshd; Set-Service sshd -StartupType Disabled` (elevated)

## ข้อสังเกตที่ยังอยู่

- ~~Tailscale "Run unattended" ของ Gateway ยังปิด~~ — ✅ **เปิดแล้ว 11 ธ.ค. 01:20** ตามที่เจ้าของสั่ง
  (`tailscale set --unattended=true`, อ่านกลับได้ `ForceDaemon: true`, ยังต่ออยู่ที่ IP เดิม, SSH ไป Dell ใช้ได้หลังเปลี่ยน)
  ⇒ Gateway อยู่บน tailnet ต่อไปแม้ไม่มีใคร logon หรือหลังรีบูตก่อน logon
- **sshd ของ Gateway เป็น OpenSSH 7.7 (ปี 2018)** และ Windows ค้างที่ build 19045.4651 ซึ่งเป็นระดับ patch
  ราวกลางปี 2024 — ความเสี่ยงต่ำเพราะรับได้แค่ IP ของ Dell ผ่าน tailnet และ key เท่านั้น แต่ควรรู้ไว้
- ไฟล์ test ของสคริปต์ใช้ค่าสมมติ (100.64.0.x, 192.0.2.x, key สังเคราะห์) — ค่าจริงของเครื่องอยู่ที่ไฟล์นี้ที่เดียว
  (commit e70a463 เคยใส่ค่าจริงไว้ในไฟล์ test และยังอยู่ในประวัติ git)
