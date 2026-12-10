# SSH ระหว่าง Gateway กับ Dell ผ่าน Tailscale — 11 ธ.ค. 2026

เจ้าของสั่ง: ให้สองเครื่อง SSH หากันได้ทั้งสองทาง ด้วย key เท่านั้น (ไม่ใช้รหัสผ่าน) และวิ่งบน Tailscale เท่านั้น
ทำร่วมกันสองฝั่ง: session บนเครื่อง Dell ทำฝั่ง Dell, session บน Gateway ทำฝั่ง Gateway
ขั้นที่ต้องใช้สิทธิ์ admin เจ้าของเป็นคนรันเอง (session บน Gateway ไม่มี token แบบ elevated)

## Gateway (EDGE_GATEWAY)

| | |
|---|---|
| Windows hostname | Whizdonlift-Gateway (สะกดแบบนี้จริง) |
| Tailscale | whizdomlift-gateway = 100.101.11.89 |
| ผู้ใช้ที่ login | administrator |
| sshd | OpenSSH_for_Windows 7.7 (FoD ของ Windows 10) |
| host key ed25519 | `SHA256:4VywbmaH56cxa40vY8Gq/4amxlwvjTWtcKxbw4fKT+M` |
| key ขาออก (ed25519) | `SHA256:+ToMvtkCdh55uIKgfc/l/+6khbdPM1UyJFlj7K/Pe2o` |
| ชื่อเรียกเครื่อง Dell ใน `~/.ssh/config` | `whizdomlift-dell` |

**รายละเอียดฝั่ง Dell (PLATFORM_SERVER) ไม่อยู่ในไฟล์นี้โดยตั้งใจ** — Dell เป็นเครื่องของ lms-ng ซึ่งถือข้อมูลเครื่อง
เป็นส่วนตัว (repo นี้เป็น public) บันทึกฝั่ง Dell เก็บนอก git บนเครื่อง Dell เอง

host key ทุกตัวเทียบกันสามแหล่งก่อนปักใน `known_hosts`: ค่าที่อ่านจากดิสก์ของเครื่องนั้น, `ssh-keyscan` จากอีกเครื่อง
และค่าที่ส่งข้ามมาทางข้อความระหว่าง session — ตรงกันทุกแหล่ง `StrictHostKeyChecking yes` ทั้งสองฝั่ง

## ชั้นป้องกัน (ฝั่ง Gateway)

1. **Tailscale policy** — grant เฉพาะ Dell → Gateway `tcp:22` และทางกลับ
   (session บน Dell แก้ใน admin console ตามคำขอของเจ้าของ — ก่อนหน้านั้น policy ไม่มี rule ให้สองเครื่องนี้เลย)
2. **Windows Firewall** — rule `OpenSSH-Server-In-TCP` รับเฉพาะ remote `100.64.0.0/10`
   · `Tailscale-In` (IPv4 และ IPv6) รับเฉพาะที่ส่งถึง IP ของ Tailscale เอง ซึ่งมาได้ทาง tunnel เท่านั้น
   เพราะทุก interface ปิด forwarding และ weak host receive (ตรวจแล้วครบ 14 รายการ ทั้ง v4/v6)
   · rule ของแอป Store 31 ตัวที่ดูเหมือนเปิดทุกพอร์ต ผูกกับ app package ของมันเอง ใช้กับ sshd ไม่ได้ — **อย่าไปปิดมัน**
3. **sshd** — block ที่จัดการโดยสคริปต์อยู่บนสุดของ `C:\ProgramData\ssh\sshd_config`: key อย่างเดียว
   (`AuthenticationMethods publickey`, `PasswordAuthentication no`), `MaxAuthTries 3`, ปิด TCP/agent forwarding
4. **key** — ใน `C:\ProgramData\ssh\administrators_authorized_keys` (ACL: Administrators + SYSTEM) มี key ของ Dell
   ตัวเดียว ผูก `from=` กับ IP tailnet ของ Dell

> ⚠️ SSH ของบัญชีกลุ่ม Administrators บน Windows ได้ token admin เต็ม ไม่มี UAC — ใครถือ private key ของ Dell
> สั่งงานบน Gateway ได้เท่ากับคอนโซล admin รวมถึงสิ่งที่ session บน Gateway เองถูกห้ามทำ
> ชั้น 1, 2, 4 จึงผูกกับ IP ของ Dell ทั้งหมด · ฝั่ง Dell แจ้งว่าจะรันผ่าน SSH เฉพาะคำสั่งอ่านอย่างเดียว

## หลักฐานว่าใช้ได้จริง

- Gateway → Dell: `ssh whizdomlift-dell "hostname; whoami"` → ชื่อเครื่องและผู้ใช้ของ Dell ตรงตามคาด exit 0
  · ปิด pubkey แล้วลอง password/keyboard-interactive → `Permission denied (publickey)` exit 255
- Dell → Gateway: `Whizdonlift-Gateway` / `whizdonlift-gat\administrator` exit 0 · ไม่มี key → `Permission denied (publickey)`
  · ยืนยันจากฝั่ง Gateway เองใน event log `OpenSSH/Operational`:
  `00:59:07 Accepted publickey for administrator from <IP tailnet ของ Dell> ... ED25519 <fingerprint key ของ Dell>`
- ทดสอบจาก Gateway ถึงตัวเอง: server เสนอวิธี login แค่ `publickey` · key ที่ไม่ได้อนุญาตถูกปฏิเสธ
- การทดสอบแบบลบข้าม LAN **สรุปผลไม่ได้**: สองไซต์ใช้ subnet LAN ซ้ำกัน ⇒ การจำกัดขอบเขตพิสูจน์ด้วยการอ่าน rule
  ในเครื่อง + Tailscale grant

log ของการรันแบบ elevated: `ssh_setup_20261211_004511.txt` (รอบแรก — หยุดเองก่อนเปิด sshd เพราะการตรวจ rule
เข้มเกินจริง) และ `ssh_setup_20261211_005701.txt` (รอบสอง — ครบทุกขั้น; บรรทัด NOT READY ท้าย log มาจากบั๊กของ
ขั้นตรวจท้ายสคริปต์บน OpenSSH 7.7 แก้แล้วใน 982e15f) · ⚠️ สอง log นี้มี IP tailnet, ชื่อผู้ใช้ และ fingerprint ของ key
ฝั่ง Dell อยู่ (push ไปก่อนที่ session บน Dell จะทักเรื่องนโยบายข้อมูล) — จะเก็บ ลบออกจาก HEAD หรือเขียนประวัติใหม่ ให้เจ้าของตัดสิน

## วิธีใช้งานต่อ

- **ตรวจสถานะ** (ไม่แก้อะไร): `scripts\setup_ssh_tailscale.ps1 -Check` — elevated ได้ 0 = ครบ ·
  ไม่ elevated ได้ 2 = ไม่เจอปัญหาในส่วนที่อ่านได้ แต่ firewall/ค่าจริง/key ยังไม่ได้ตรวจ · 4 = มีปัญหา
- **เพิ่ม key**: วางไฟล์ `.pub` (บรรทัดเดียว ขึ้นต้นด้วย `from="<IP tailnet ของเจ้าของ key>"` ได้) ไว้ใน
  `C:\Users\Administrator\.ssh\peers\` แล้วรันสคริปต์แบบ elevated อีกครั้ง — key เดิมยังอยู่
- **ถอน key**: แก้ `C:\ProgramData\ssh\administrators_authorized_keys` แบบ elevated (สคริปต์ไม่ลบ key ให้)
  และลบไฟล์ใน `peers\` ด้วย ไม่งั้นรันครั้งหน้าจะใส่กลับ
- **ปิด SSH ทั้งหมด**: `Stop-Service sshd; Set-Service sshd -StartupType Disabled` (elevated)

## ค้างอยู่ / ให้เจ้าของตัดสินใจ

- ~~Tailscale "Run unattended" ของ Gateway ยังปิด~~ — ✅ **เปิดแล้ว 11 ธ.ค. 01:20** ตามที่เจ้าของสั่ง
  (`tailscale set --unattended=true`, อ่านกลับได้ `ForceDaemon: true`, ยังต่ออยู่ที่ IP เดิม, SSH ไป Dell ใช้ได้หลังเปลี่ยน)
  ⇒ Gateway อยู่บน tailnet ต่อไปแม้ไม่มีใคร logon หรือหลังรีบูตก่อน logon
- **sshd ของ Gateway เป็น OpenSSH 7.7 (ปี 2018)** และ Windows ค้างที่ build 19045.4651 ซึ่งเป็นระดับ patch
  ราวกลางปี 2024 — ความเสี่ยงต่ำเพราะรับได้แค่ IP ของ Dell ผ่าน tailnet และ key เท่านั้น แต่ควรรู้ไว้
- **ค่าจริงของเครื่องในประวัติ git**: commit e70a463 ใส่ IP ของ Tailscale/LAN และ public key ของทั้งสองเครื่องไว้ใน
  ไฟล์ test (แก้เป็นค่าสมมติแล้วใน 746886d) — ไม่ใช่ความลับ แต่ยังอยู่ในประวัติ การลบต้องเขียนประวัติใหม่ซึ่งเจ้าของไม่อนุญาต
