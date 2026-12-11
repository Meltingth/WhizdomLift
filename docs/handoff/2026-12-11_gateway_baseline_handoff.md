# Gateway baseline → Server handoff — 11 ธ.ค. 2026

เอกสารส่งต่อจากฝั่ง **Gateway (Edge / Capture)** ถึงฝั่ง **Server (Backend / Database / HUD)** ของ LMS-NG
ทำจากการตรวจ baseline บนเครื่อง Gateway จริง — ไม่ได้เปิด COM ไม่ได้หยุดหรือ restart Capture
ไม่ได้เริ่ม publisher และไม่ได้ส่ง telemetry ไป Server

> **ฉบับนี้ sanitized สำหรับ Git:** ไม่มี hostname, IP, ชื่อผู้ใช้, หมายเลข COM, PID หรือบรรทัด log จริง
> ตัวเลขที่มาจาก log จริงให้ไว้เป็นระดับขนาดเท่าที่จำเป็นต่อการ sizing เท่านั้น
> รายการเครื่องจริง ตัวเลขละเอียด และหลักฐานดิบ อยู่ในรายงาน local บนเครื่อง Gateway (นอก Git — ขอจากเจ้าของ)
>
> เอกสารนี้และ fixture อยู่บน branch `feat/gateway-baseline-handoff` — **ยังไม่ merge เข้า `main`** และยังไม่ผ่านการรีวิวของ Architect
>
> สถานะ: `nextAllowedAction = WAIT_FOR_ARCHITECT` · ไม่มี gate ใดถูกเปิดหรือแตะ

---

## 1. สรุปสำหรับคนรีบ

| เรื่อง | ข้อเท็จจริงที่ตรวจแล้ว |
|---|---|
| Capture | ลิฟต์ 1, 2, 3, 5 เก็บข้อมูลสดต่อเนื่อง (ตรวจจาก process + lock + log โตจริง + แถวข้อมูลล่าสุด + identity) · ลิฟต์ 4 ไม่มีบอร์ดและไม่มี logger (ปิดใช้งานตั้งแต่ 12 ก.ย. 2026) |
| Publisher / outbox / ACK / replay / shadow | **ยังไม่มีโค้ดเลย** ทั้งบน `main`, ทุก branch ในเครื่อง และบน GitHub ของ repo นี้ — มีแต่ Contract ที่ vendor ไว้กับเครื่องมือตรวจ hash |
| Contract ฝั่ง Gateway | `2.0.0-draft.3` · `sha256:b760b68a99a7490ec1d8f75d11de2f3ae22a943d67b4a06f3656e8e78ed7b249` · status `DRAFT` · vendor ไว้บน branch `feature/lms-ng-revise-v2` (commit `96da07d`, อยู่บน GitHub ของ repo นี้) ไม่ได้อยู่บน `main` |
| 🔴 Contract ไม่ตรงกันสองฝั่ง | repo `lms-ng` บน GitHub (`codex/frontend-hud` @ `7defb01`) ยังเป็น **`2.0.0-draft.2`** (`sha256:ed2414fb…18b3`) ซึ่งบันทึกฝั่ง Gateway ระบุว่าถูกปลดแล้ว · commit ต้นทางของ draft.3 ใน lms-ng (`1fbff8e`) **ยังไม่อยู่บน GitHub ของ lms-ng** — ดูข้อ 7 |
| 🟠 Identity ของลิฟต์ยังไม่ยืนยัน | การจับคู่ `LIFT=n` ↔ `W-0n` มาจากแผนฉบับเก่า และ UUID ยังไม่มีบน Gateway — **OPEN** จนกว่า registry ของ Backend ยืนยัน (ข้อ 2) |
| ข้อมูล floor ใหม่ | W-05: จอดยืนยันโดยเจ้าของ 4 จุด (ชั้น 7/18/19/20 ↔ รหัส 9/21/22/23) — ดูข้อ 4 · การกำหนด `floorDisplay`/profile ยังเป็นของ Backend |
| สิ่งที่ส่งมาพร้อมเอกสารนี้ | fixture ของ capture log แบบสังเคราะห์ 13 ชุด + ผลที่ตัวถอดรหัสปัจจุบันอ่านได้ + test — `tests/fixtures/capture_log/` · เป็น **รูปแบบ log ดิบของ Edge** สำหรับคนเขียน reader ฝั่ง Gateway ไม่ใช่ message ตาม Contract (ข้อ 9 รายการที่ 12) |

---

## 2. Identity

| ระดับ | ค่าที่ Edge รู้ | หมายเหตุ |
|---|---|---|
| Gateway | logical role `GW-WHZ-01` (`gatewayCode`), `siteCode = whz` ตามแผน | UUID (`organizationId`, `siteId`, `gatewayId`, `producerId`) **ยังไม่มีบน Gateway** — ต้องมาจาก registry ของ Backend |
| ลิฟต์ | ตัวตนจริงบน Edge คือ **เลขที่บอร์ดประกาศเอง** `LIFT=<n>` ใน identity line ทุก 30 วิ (compile ลง firmware) | **OPEN:** `elevatorCode` `W-01`…`W-05` ↔ `LIFT=1`…`5` อ้างจากแผน backend v1.3 §6 (`LIFT_ID` = เลขลิฟต์จริงของอาคาร, W-05 = ลิฟต์ service) · แผน v2.0 ไม่มีตาราง `LIFT=n → W-0n → UUID` — ให้ registry ยืนยันและบอกว่า Gateway จะอ่าน binding นี้จากไหน |
| W-04 | ไม่มีบอร์ด ไม่มี logger ไม่มี log ใหม่ | "expected absent" — ไม่ใช่ความล้มเหลวของ fleet และห้าม auto-commission (TEST_MATRIX G14) |
| Firmware | ทั้งสี่บอร์ดประกาศ `FW IODebug 1.2.2 2026-08-31` | ตรงกับ `FW_VERSION`/`FW_DATE` ใน `IODebug/IODebug.ino` |
| หมายเลข COM | **ไม่ใช่ identity** — Windows เปลี่ยนเลขได้เมื่อย้ายช่องเสียบ | logger ผูกพอร์ตจาก identity line (`--follow`) และหยุดบันทึกเมื่อบอร์ดบนพอร์ตประกาศเลขอื่น |
| TEST | fixture ใช้บอร์ดสมมติ `LIFT=9` (และ `8` เป็น "บอร์ดผิดตัว") | ไม่มีอะไรชี้ไปที่ `W-0x` จริง · แผน v2.0 (C.4) ยกตัวอย่าง TEST display เป็น `S-01`…`S-03` และให้ producer ฝั่ง TEST ปฏิเสธเป้า `W-*` ตั้งแต่ก่อนเชื่อมต่อ — ค่าจริงต้องมาจาก registry · seed ฉบับร่างใน lms-ng (`database/seeds/test.sql`) ใช้ `GW-SIM-01` กับ `S-01`…`S-03` สามตัว — shadow ของลิฟต์จริงสี่ตัวต้องมี TEST elevator สี่ตัว |

Capture ทำงานแบบ **รับอย่างเดียว**: logger รันด้วย `--listen` (ไม่ส่ง byte ออกสาย) บนลิงก์ RS485 ทางเดียว
และ firmware ตั้งทุกขาเป็น input — ระบบนี้ไม่มีเส้นทางส่งคำสั่งไปตู้ควบคุมลิฟต์

---

## 3. รูปแบบข้อมูลที่ Capture ให้ได้

แหล่งข้อมูลเดียวของ Edge ตอนนี้คือไฟล์ข้อความ `capture_lift_<n>.log` หนึ่งไฟล์ต่อลิฟต์ เขียนต่อท้ายทีละบรรทัด
(line-buffered, CRLF) โดย logger ตัวเดียวต่อลิฟต์ รูปแบบบรรทัดแต่ละชนิดพร้อมตำแหน่งโค้ดที่เขียน อยู่ใน
[tests/fixtures/capture_log/README.md](../../tests/fixtures/capture_log/README.md)

แถวข้อมูล: `HH:MM:SS.mmm  <board_ms>  <mask 13 หลัก hex>  <รายชื่อขาที่ปิด>`

| ข้อมูล | ได้จากอะไร | ข้อควรระวัง |
|---|---|---|
| lift / board identity | identity line `--- FW IODebug <ver> <date> LIFT=<n> HH:MM:SS ---` ทุก 30 วิ (นาฬิกาบอร์ด) | แถวที่อยู่ระหว่าง identity line สุดท้ายที่ถูกต้อง กับ marker `wrong board` ต้องไม่ถือเป็นของลิฟต์นี้ |
| `floorRaw` | รหัสตำแหน่ง 6 บิต = `1·D24 + 2·D25 + 4·D26 + 8·D27 + 16·D28 + 32·D29` (อ่านจาก mask; หน้าสัมผัสปิด = บิต 0) | รหัส 0 และ 48–63 ไม่ใช่ชานจอด (สายตำแหน่งเปิดหมด/ลัดวงจร) · ระหว่างเปลี่ยนรหัสมีค่ากลางทางอายุ 1–8 ms (ส่วนใหญ่ 2–4 ms) |
| motion | `D16` RUNNING: ปิด = กำลังวิ่ง | — |
| direction | `D19` UP, `D20` DN | ก่อนถึงปลายทาง ~3 วิ ตู้ควบคุมสลับเป็นทิศของ **เที่ยวถัดไป** แล้ว ⇒ ต้องใช้แนวโน้มของรหัสที่ผ่านมา · UP+DN ปิดพร้อมกันข้ามการเปลี่ยนรหัส = ขัดแย้ง · สาย UP ของลิฟต์ตัวหนึ่งมีพัลส์รบกวน ~2 ms ขณะหน้าสัมผัสเปิด ⇒ ทิศต้องผ่าน debounce เหมือนกัน |
| สถานะ | `D17` SAFETY (normally closed) | แปลได้แค่ "หน้าสัมผัสอ่านได้ว่าปิด/เปิด" — ยังไม่เคยทดสอบกับวงจรนิรภัยจริง |
| FIRE / FIRE RETURN | **ไม่มี** — ยังระบุขาไม่ได้ | `operatingMode` ของ REAL ต้องเป็น `UNKNOWN` |
| timestamp | เวลา PC `HH:MM:SS.mmm` **ไม่มีวันที่** + `board_ms` (นับจากบอร์ดบูต, 32 บิต วนทุก 49.7 วัน, ช้ากว่า PC 0.78%) | วันที่ต้องอนุมานจาก session header + การข้ามเที่ยงคืน · เวลา PC คือเวลาที่ logger อ่านก้อนข้อมูลเสร็จ ไม่ใช่เวลาที่หน้าสัมผัสเปลี่ยน (ดูข้างล่าง) |
| quality | (1) per-pin debounce 250 ms บน `board_ms` (2) ช่วงที่ "ไม่ได้ยินบอร์ด": เงียบเกิน 90 วิ, `link lost`, `searching`, `wrong board`, `board restarted`, `capture stopped` (3) identity ตรงหรือไม่ | สถานะห้ามลากข้ามช่วงที่ไม่ได้ยิน · ช่วงเงียบไม่มี marker อะไรเลย ต้องตรวจจากเวลาเอง |

ข้อที่ consumer ต้องรู้เพิ่ม (ยืนยันจากโค้ด logger และจากท้าย log จริง — grammar ใน README ตรงกับทุกบรรทัดที่สุ่มตรวจ):

- **หลังเปิดพอร์ตทุกครั้ง logger ทิ้งแถวที่เข้ามาจนกว่าจะเห็น identity line** (`listen_check`) — ปกติไม่เกิน ~30 วิ (รอบ identity ถัดไป),
  40 วิเมื่อเห็นแต่แถวข้อมูลไม่เห็น identity, และ 75 วิคือ timeout ที่ถือว่าเปิดไม่สำเร็จ · ไม่มีบรรทัดบอกว่าทิ้งไปกี่แถว —
  ช่วงนั้นถูกคร่อมด้วย `capture started` หรือ `link lost` ก่อน และ identity + `listening (one-way)` หลัง
- **token `board_ms` ที่เสียหายทำให้ logger ปิดแล้วเปิดพอร์ตใหม่** (`int(ms)` ไม่ได้ถูกตรวจก่อนเหมือน mask → `ValueError` → เส้นทาง `link lost`)
  ⇒ บรรทัด `link lost` ไม่ได้แปลว่าสายหลุดเสมอไป และมีช่วงว่าง ~3 วิ + เวลารอ identity ตามข้อบน · ยังไม่เคยเกิดใน log จริง (fixture `corrupt_frame`)
- **บรรทัดที่บอร์ดส่งมาผิดรูป:** เฉพาะบรรทัด `ST ` ที่จำนวนช่อง/ความยาว mask/ตัวอักษร hex ผิด ถูกนับเป็น rejected และไม่ถูกเขียน ·
  บรรทัดที่ขึ้นต้น `FW ` ถูกเขียนลง log **ตามที่ได้รับโดยไม่ตรวจ** (identity line ที่เสียหายจึงเข้า log ได้) ·
  บรรทัดอื่นถูกทิ้งโดยไม่นับ · ยอด rejected ถูกเขียนเฉพาะเมื่อ session จบด้วยไฟล์ `STOP_CAPTURE` —
  session ที่จบเพราะ process ถูกปิดหรือเครื่องรีบูต (กรณีปกติของ Gateway) ไม่มียอดนี้
- **เวลา PC ของแถวคือเวลาที่ logger อ่านก้อนข้อมูลเสร็จ:** logger อ่านพอร์ตด้วย timeout 0.5 วิ แถวที่มาในก้อนเดียวกันจึงได้เวลาเดียวกัน
  (แถวติดกันจำนวนมากมีเวลา PC ซ้ำกัน) และเวลา PC ช้ากว่าเวลาที่บอร์ดส่งได้เกิน 1 วิ — มีผลกับงบ latency 2 วิ ·
  เป็นเวลาท้องถิ่นของ Gateway (+07:00 ไม่มี DST) ไม่ใช่ UTC · ให้เรียงตามลำดับในไฟล์ และวัดช่วงเวลาด้วย `board_ms` ภายในบูตเดียว
- **อย่าคาดหวังแถวซ้ำทุก 60 วิ**: การเปลี่ยนขาใดก็ตาม รวมสัญญาณรบกวน รีเซ็ตตัวจับเวลา 60 วิของบอร์ด — ลิฟต์ตัวหนึ่งมีพัลส์รบกวนบนขาที่ไม่ได้ต่อ (`D18`)
  และบนสาย UP (`D19`) ขณะหน้าสัมผัสเปิด จึงแทบไม่มีแถวซ้ำเลยทั้งวัน (แต่มีแถวเข้าถี่กว่าปกติ)
- 🔴 **แผนที่บิตตำแหน่งของลิฟต์ 1 เปลี่ยนกลางไฟล์:** ประวัติก่อนการซ่อมสาย (12 ก.ย. 2026 15:38:58) ต้องถอดด้วย `POSITION_BITS_B`
  หลังจากนั้นใช้ `POSITION_BITS` ชุดเดียวกับลิฟต์อื่น · จุดตัดคือจุดรีเซ็ตนาฬิกาบอร์ด **จุดสุดท้าย** จากสามจุดที่หน้าตาเหมือนกัน
  และเกณฑ์ที่ใช้ได้คือ cascade (D24 สลับราว 2 เท่าของ D25) ไม่ใช่ "มีรหัสเลขคี่" — รายละเอียดใน `CLAUDE.md` §3.2 ·
  ถอดด้วยแผนที่เดียวทั้งไฟล์จะได้ชั้นผิดโดยไม่มี error ⇒ ต้องตัดสินว่าประวัติช่วงนั้นอยู่ในขอบเขต replay หรือไม่
- **รูปแบบเก่าในประวัติ log**: session header ที่ไม่มี `lift=`/`port=`, บรรทัด stop ที่ไม่มียอด rejected, `board restarted (clock A -> B)`,
  identity line ที่ไม่มี `LIFT=`, และ `# lift:` ที่เป็นตัวอักษร — เกี่ยวเฉพาะการ replay log เก่า

จังหวะ: heartbeat ทุก 60 วิของนาฬิกาบอร์ด, identity ทุก 30 วิ (ค่าคงที่ใน firmware) ·
ระดับขนาดสำหรับ sizing: ทั้ง fleet เฉลี่ยราว **1 แถวดิบต่อวินาที**, หลัง debounce เหลือราวครึ่งหนึ่ง, log โตรวมกัน **ไม่ถึง 10 MB ต่อวัน** ·
ยังไม่ได้วัด peak ต่อวินาที, ขนาดต่อ record และปริมาณ backlog ตามระยะเวลาที่ Server หยุด (ข้อ 10)

### 3.1 ช่องของ Contract (draft.3) ที่ได้จาก capture log อย่างเดียว

| ช่อง | ได้ไหม | อย่างไร / ติดอะไร |
|---|---|---|
| `floorRaw` | ได้ | รหัสตำแหน่งเป็น string `"0"`…`"63"` |
| `motion` | ได้ | จาก RUNNING หลัง debounce |
| `direction` | ได้บางส่วน | UP/DOWN จากหน้าสัมผัส + แนวโน้มรหัส · ความหมายของ `IDLE`/`UNKNOWN` ตอนจอดและตอนขัดแย้งต้องให้ Contract ตัดสิน |
| `operatingMode` | ไม่ได้ | ไม่มีแหล่งยืนยัน ⇒ `UNKNOWN` |
| `statusPoints.RUNNING`, `.SAFETY_DEVICE` | ได้ | สถานะหน้าสัมผัส |
| `raw.maskHex`, `raw.boardMs` | ได้ | จากแถวข้อมูลตรง ๆ |
| `raw.port`, `raw.firmware` | ได้ | จาก session header / `rebound` marker และ identity line |
| `dataQuality.rejectedLines` | ไม่ได้แบบสด | logger นับไว้ในหน่วยความจำ เขียนเฉพาะในบรรทัด `capture stopped` เมื่อหยุดด้วย `STOP_CAPTURE` |
| `eventTime` / `observedAt` | ได้บางส่วน | เวลา PC ของแถว + วันที่ที่อนุมาน · นาฬิกา Gateway ไม่ได้ sync ต่อเนื่อง (ข้อ 8) ⇒ `clockQuality` ยังอ้าง `SYNCED` ไม่ได้ |
| `sourceRef.captureSession`, `.sourceOffset` | ได้ | เวลาใน session header + byte offset ในไฟล์ |
| `messageId`, `producerId`, `producerEpoch`, `bootId`, `streamId`, `streamSeq` | ไม่มีใน capture | เป็นของ Gateway Agent / outbox ที่ยังไม่มี |
| `floorDisplay`, `floorKind`, profile | **ไม่ใช่ของ Edge** | Backend เป็นเจ้าของ |

---

## 4. ข้อมูล floor mapping ใหม่ของ W-05 — หลักฐาน ไม่ใช่ profile

แผน (A.7) กำหนดว่า W-05 รู้แน่แค่ `1→B1, 2→1, 47→44` และ "การจอดครั้งเดียวปิดได้เฉพาะ anchor นั้น"
ข้อมูลข้างล่างจึงส่งเป็น **หลักฐานแยกตามชนิด** ให้ Backend ตัดสินเอง — ไม่ใช่ตารางที่ Edge กำหนด

| รหัส (`floorRaw`) | ชั้น | `evidenceType` | แหล่ง |
|---|---|---|---|
| 9, 22, 21, 23 | 7, 19, 18, 20 | `OPERATOR_CONFIRMED` | เจ้าของกดลิฟต์เองจากในตัวรถ 10 ธ.ค. 2026 ไม่มีใครแตะตู้ — เวลาและระยะจอดอยู่ใน `CLAUDE.md` §3.4 และ `LIFT_STATUS.md` |
| 1, 2, 47 | B1, 1, 44 | `OPERATOR_CONFIRMED` | blind test 12 ก.ย. 2026 (มีอยู่เดิม) |
| 12–20, 24–46 | 9–17, 21–43 (รหัส − 3) | `INFERRED` | นับจำนวน: รหัส 12–47 มีการจอดจริงทุกรหัส = 36 ระดับ ตรงกับชื่อชั้น 9–44 รวมชั้น 19 = 36 ชื่อ และเรียงตามลำดับ — ยังไม่ได้จอดยืนยันทีละชั้น |
| 3, 5, 6, 7, 8, 10 | 2, 3, 4, 5, 6, 8 | `INFERRED` | **ยืมจากตารางของลิฟต์โดยสาร** + สถิติการจอด — ไม่เคยมีการจอดยืนยันโดยผู้ปฏิบัติงานบน W-05 ที่ชั้นเหล่านี้ (แผน A.7 ห้ามใช้รหัสของลิฟต์โดยสารกับ W-05 โดยไม่มีหลักฐาน) |
| 4, 11 | (ไม่ใช่ชานจอด) | `OBSERVED` | ตามเกณฑ์ใน `CLAUDE.md` §3.4 (RUNNING เปิดขณะ SAFETY ปิด) ไม่มีการจอดเลยในราวสามเดือน · นับด้วยเกณฑ์หยาบกว่า (RUNNING เปิด ≥ 3 วิ ไม่ดู SAFETY) พบหลักหน่วย เทียบกับหลักร้อยถึงหลักพันของรหัสข้างเคียง |

- **Source / commit:** `7517e1f` ("Lift 5 floor table: the extra landing is floor 19") — บันทึกใน `CLAUDE.md` §3.4 และ `LIFT_STATUS.md`
  หัวข้อ "ผลทดสอบชั้น Lift 5"
- ⚠️ **ข้อที่ขัดกับแผน ต้องให้ Architect ตัดสิน:** commit เดียวกันทำให้เครื่องมือ CLI ของ Edge (`lift_decode.floor_label()`
  ที่ `lift_now.py` ใช้แสดงผล) เรียกชื่อชั้นของ W-05 ครบทุกรหัส (รวมแถว `INFERRED` ทั้งสองแถวข้างบน) —
  เจ้าของสั่งให้อัปเดตตารางชั้นในโค้ดและเอกสารผลทดสอบในวันนั้น (เป็นคำสั่งระหว่างทำงาน ไม่ได้บันทึกใน commit message) —
  ทั้งที่แผนถือว่ารหัส 3–46 เป็น `UNCALIBRATED` จนกว่า Backend จะมี mapping · เป็นแค่การแสดงผลสำหรับผู้ปฏิบัติงานบน Gateway **ไม่ใช่ `floorDisplay`**
  และ publisher ในอนาคตต้องส่ง `floorRaw` อย่างเดียว · fixture ของ Contract (`state_w05_uncalibrated_code47.json`) และ test C07 ไม่ได้ถูกแตะ

---

## 5. สิ่งที่มีแล้ว / ยังไม่มี (ตรวจจากโค้ดจริง ไม่ใช่จากเอกสาร)

**มีแล้ว**

- Capture: `log_lift.py` (logger), `scripts/start_captures.ps1` (watchdog/launcher), Scheduled Task ที่ไม่ต้อง logon,
  per-lift lock + pid + exit record, identity check และ `--follow`
- เครื่องมืออ่านอย่างเดียว: `capture_status.py` (สุขภาพ capture), `lift_now.py` (ตำแหน่งปัจจุบัน/จุดจอด), `lift_decode.py` (แผนที่บิต + debounce)
- Test ที่ไม่แตะพอร์ตจริง: `tests/test_lift_now.py`, `test_capture_status.py`, `test_lift_claim.py` (serial ปลอม), `test_follow.py`, `test_port_resolver.py`
- Contract ที่ vendor ไว้ + `scripts/sync-contracts.ps1` + `tests/test_contracts.py` — เฉพาะบน branch `feature/lms-ng-revise-v2`
- **ใหม่ในรอบนี้ (บน branch ของเอกสารนี้ ยังไม่ merge):** fixture ของ capture log แบบสังเคราะห์ + ผลคาดหวัง + test
  (`tests/fixtures/capture_log/`, `tests/test_capture_fixtures.py`)

**ยังไม่มี (ค้นทุก branch ในเครื่อง + branch บน GitHub ของ repo นี้ + service บนเครื่อง)**

- Gateway Agent / MQTT publisher · MQTT client dependency (ไม่มี paho หรือเทียบเท่า)
- durable outbox · application ACK handling · backlog replay
- shadow / offline log reader ที่มี checkpoint
- ไฟล์ config ของ agent (เช่น `config/lms_gateway_agent*.json` ที่ Contract อ้างถึง) · identity registry บน Gateway
- TLS material / credentials ของ broker
- การหมุน (rotation) ของ log — แต่ละไฟล์โตต่อเนื่องตั้งแต่เริ่มโครงการ
- กลไก hold/stop รายลิฟต์ — มีแต่ไฟล์ `STOP_CAPTURE` ที่หยุดทุกตัว **และไม่ใช่ hold ที่คงอยู่**: logger ที่เริ่มใหม่ลบไฟล์นี้เอง
  (`log_lift.py:709-712`) และ watchdog ทุก 15 นาทีไม่ดูไฟล์นี้ ⇒ P2-CANARY ยัง BLOCKED ตามเดิม
- `scripts/deploy-phase.ps1` กล่าวถึงการ restart "agent service (NSSM)" — ไม่มี service นั้นและไม่มี NSSM บนเครื่อง

---

## 6. วิธีอ่านข้อมูลสำหรับขั้น Offline / Shadow ที่เสนอ (ยังไม่ได้ทำ — รอ G-A และ Architect)

หลัก: **อ่านไฟล์ log ที่ logger เขียนอยู่แล้ว แบบอ่านอย่างเดียว** — ไม่เปิด COM (logger ถือพอร์ตแบบ exclusive)
และไม่แก้ `log_lift.py`

1. **เปิด-อ่าน-ปิดทุกรอบ** (ไม่ถือ handle ค้าง ไม่ lock): ดูขนาดไฟล์ ถ้าโตกว่า cursor จึงเปิดแบบ read, seek ไปที่ cursor, อ่าน แล้วปิด
   — handle ที่ค้างจะขวางการ rename/แทนที่ไฟล์บน Windows
2. **รับเฉพาะถึง line end ตัวสุดท้าย** — บรรทัดท้ายที่ยังเขียนไม่จบต้องรอรอบถัดไป (fixture `malformed_frame` — ตัวถอดรหัสปัจจุบันยังไม่ทำตามข้อนี้)
3. **cursor แบบ durable ต่อไฟล์** (byte offset + เวลา session header + `board_ms` ล่าสุด + identity ล่าสุด) เก็บในที่ของ reader เอง
   ไม่เขียนอะไรลงโฟลเดอร์ของ Capture · บันทึก cursor หลังจาก record ที่ได้ถูก enqueue แบบ durable แล้วเท่านั้น (G07)
   · ไฟล์เล็กกว่า cursor = ถูกตัด/แทนที่ ⇒ เริ่มใหม่พร้อม quality flag
4. **identity gating**: รับแถวเมื่อ identity line ล่าสุดตรงกับลิฟต์ของไฟล์ · แถวหลัง marker ที่แปลว่าไม่ได้ยินบอร์ด ต้องรอ identity ใหม่ (G03, fixture `identity_change`)
5. **debounce แบบ streaming** ทีละขา 250 ms บน `board_ms`: สถานะล่าสุดยืนยันได้เมื่อแถวถัดไปแสดงว่าผ่านไป ≥ 250 ms
   หรือเมื่อนาฬิกา monotonic ของ reader เกินเกณฑ์โดยไม่มีแถวใหม่ (G05)
6. **เวลา**: ตอนอ่านสด เวลา PC ของแถวห่างจากเวลาของ reader ไม่กี่วินาที จึงกำหนดวันที่ได้แทบไม่กำกวม ·
   ตอน replay log เก่า ให้เดินจาก session header และนับการข้ามเที่ยงคืน แล้วติด `TIME_UNCERTAIN` เมื่อสายโซ่ขาด (G09, G15)
7. **TEST identity เท่านั้น** ในขั้น shadow และ publisher แยกจาก reader (G10: publisher ค้างต้องไม่บัง reader)
8. **อ่านแบบ incremental เสมอ** — ห้ามอ่านทั้งไฟล์เข้าหน่วยความจำ: ไฟล์ใหญ่ระดับร้อย MB และเครื่องมี 2 core / 8 GB ที่ใช้ร่วมกับ logger
9. หลักฐานที่ต้องมีเมื่อทำจริง: hash ของ log ก่อน/หลังไม่เปลี่ยนเพราะ reader, ไม่มีการเปิด COM, logger ยังเขียนต่อได้ระหว่างอ่าน
   (แถวไม่ถูกเขียนช้าลงอย่างมีนัย) — **ยังไม่ได้พิสูจน์ในรอบนี้**

ยังไม่ได้ตัดสิน (ของ Architect): reader รันด้วยบัญชีไหนและวางไว้ที่ใด · อ่านไฟล์สดตรง ๆ หรืออ่านสำเนา ·
นโยบาย rotation/checkpoint ของ log (แผน P1-SHADOW กล่าวถึง; reader ต้องไม่เป็นผู้หมุนไฟล์) ·
ประวัติของลิฟต์ 1 ก่อนซ่อมสายอยู่ในขอบเขต replay หรือไม่ (ข้อ 3)

ทางที่ตัดทิ้ง: เปิด serial ซ้ำ (แย่งพอร์ต), แก้ logger ให้ publish เอง (logger เป็น known-good ที่ห้ามแตะ),
ลง virtual COM/ตัวแยกพอร์ต (เปลี่ยน runtime), และการเรียก `lift_now.status()` วนซ้ำ (อ่านท้ายไฟล์ใหม่ทุกรอบ ไม่มี cursor)

---

## 7. Contract: สองฝั่งไม่ตรงกัน (ต้องตัดสินก่อนงาน P1)

| ที่ | version | tree hash | commit |
|---|---|---|---|
| repo นี้ — สำเนา vendor บน branch `feature/lms-ng-revise-v2` (อยู่บน GitHub) | `2.0.0-draft.3` | `sha256:b760b68a99a7490ec1d8f75d11de2f3ae22a943d67b4a06f3656e8e78ed7b249` (40 ไฟล์) | `96da07d` · pin ไปที่ lms-ng `1fbff8e` |
| lms-ng สำเนาฝั่ง Gateway (ยังไม่ได้ push) | `2.0.0-draft.3` | hash เดียวกัน | `1fbff8e` (contract), HEAD `67a15a5` |
| lms-ng บน GitHub (`codex/frontend-hud`) | `2.0.0-draft.2` | `sha256:ed2414fb8e830a9c281499c9a5cff8ba441668acb5b98fbb2265a6da5e4d18b3` (38 ไฟล์) | `7defb01` — ไม่มี `1fbff8e` ในประวัติ |

- ตรวจสี่ทาง: `scripts/sync-contracts.ps1 -Check` ผ่าน, `tests/test_contracts.py` ผ่าน (12 ข้อ), คำนวณ tree hash ซ้ำจาก git tree ทั้งสามที่, และเทียบ blob id รายไฟล์
- ต่างกัน 9 ไฟล์: `VERSION`, `RELEASE_MANIFEST.json`, `CHANGELOG.md`, `README.md`, `enums/ui-enums.yaml`,
  `json-schema/common/ids.schema.json` (ขอบเขต int64 ของ `streamSeq`), `openapi/LMS_NG_OpenAPI.yaml` และ fixture ใหม่สองไฟล์
- ทั้งสองฉบับ status `DRAFT`, `approvedBy = null` · G-A ยังไม่ถูกอนุมัติในบันทึกฝั่งใดเลย
- **Mandate ของ Codex ระบุ draft.2 เป็นฉบับที่ freeze** (`docs/LMS-NG Codex QA, Audit and Frontend Development Mandate.md` §3:
  `candidateVersion 2.0.0-draft.2`, "Do not alter these Contract bytes") — เข้า repo นี้ใน commit `99220b9` (14 ก.ย. 2026 02:58)
  หลังจาก commit ของ draft.3 บน lms-ng ฝั่ง Gateway (`1fbff8e`, 14 ก.ย. 01:21) ราวชั่วโมงครึ่ง ⇒ **มีสอง candidate หมุนเวียนอยู่**:
  draft.2 ใน lms-ng บน GitHub และ draft.3 ที่ vendor ไว้ใน repo นี้ (bytes ครบทั้งชุดอยู่บน GitHub ที่ `96da07d`)
- สิ่งที่ **ยังไม่อยู่บน GitHub** คือประวัติของ lms-ng รอบแก้ไข: commit `1fbff8e` (การแก้ Contract + เครื่องมือ test) และ `67a15a5`
  (decision packet ของ G-A รอบแก้ไข) — การ push เป็นการตัดสินใจของเจ้าของ
- ฝั่ง Gateway ไม่ได้แก้อะไรใน Contract: ตาม AGENTS.md §16–17 เรื่องนี้ต้อง **BLOCK และรายงาน** ให้ Architect ตัดสินว่าฉบับไหนคือฉบับที่ใช้

---

## 8. เครือข่ายและวิธีเชื่อมต่อที่เสนอ

> 🔄 **แก้ไขหลังส่งรอบแรก (11 ธ.ค. 2026):** ตอนตรวจ baseline ยังไม่มีสาย LAN ถึง Server หลังจากนั้น**มีเส้นทาง LAN ตรงแล้ว**
> และ**เจ้าของสั่งให้ Gateway ต่อหา Server ทาง LAN ไม่ใช้ Tailscale** ⇒ ข้อเสนอเดิมที่ให้วิ่งบน tailnet ถูกแทนด้วยข้อเสนอข้างล่าง
> (ค่า address จริงอยู่ในรายงาน local)

สิ่งที่รู้ แยกตามที่มา:

- **วัดจาก Gateway (หลังต่อสาย):** Server ตอบ ping ทางขา Ethernet ของ Gateway โดยตรง (เป็น ARP neighbour ไม่ผ่านเราเตอร์หรือ VPN)
  latency 3–8 ms · ทาง Wi-Fi ของ Gateway ไม่มีใครตอบที่ address นั้น
- **วัดจาก Gateway:** พอร์ต `22` ของ Server ทาง LAN ยัง **timeout** — ฝั่ง Server ยังรับ SSH เฉพาะจาก address tailnet ของ Gateway
  (ทั้ง firewall, `AllowUsers` และ `from=` ของ key ตามที่บันทึกใน `docs/ops/`) ⇒ ฝั่ง Server ต้องเปิดรับ address LAN ของ Gateway ก่อน
- **Server ยืนยันตัวตนของขา LAN:** MAC ที่ Gateway เห็นตรงกับ adapter Ethernet ของ Server (ยืนยันด้วย host key ได้เมื่อ SSH ทาง LAN เปิด)
- **ข้อควรระวังที่วัดได้:** Gateway มีสองขาอยู่ใน subnet เดียวกัน (Wi-Fi ของอาคาร กับ Ethernet ที่ต่อไป Server) และ**สองขานี้เป็นคนละเครือข่าย
  ที่ใช้เลข subnet ซ้ำกันจริง** — บนสาย Ethernet มีอุปกรณ์อื่นใช้ address เดียวกับขา Wi-Fi ของ Gateway (Server รายงาน) ไม่ใช่สายเฉพาะสองเครื่อง
  · Windows เลือกขา Ethernet สำหรับทั้ง subnet เพราะ metric ต่ำกว่า (291 กับ 306) ⇒ ถ้าขา Ethernet หลุด traffic ไป address ของ Server จะออกทาง
  Wi-Fi ของอาคาร ซึ่ง DHCP อาจแจก address นั้นให้เครื่องอื่น และในทางกลับกัน การต่อออกจาก Gateway ไปหาเครื่องในเครือข่ายอาคารโดยตรงวิ่งไปสาย Ethernet
  (สภาพนี้มีมาก่อนวันนี้; internet ไม่กระทบเพราะ default route ไปทาง Wi-Fi)
- **ยังไม่ได้ทดสอบ:** คุณภาพเส้นทาง LAN ในระยะยาว และพอร์ตอื่นนอกจาก ping/22

ข้อเสนอ:

- Gateway เป็น **MQTT client ฝั่งเดียว**: ต่อออกไปหา broker บน Server ที่ `8883` ทาง LAN (MQTT 5 + TLS ตาม Contract)
  และรับ application ACK ทาง subscription `delivery/acks` ใน session เดียวกัน ⇒ ไม่ต้องเปิดพอร์ตขาเข้าบน Gateway เพิ่ม
- ต้องเพิ่ม: (1) firewall rule ฝั่ง Server ที่รับ `tcp:8883` เฉพาะจาก address LAN ของ Gateway บนขา LAN นั้น
  (2) certificate ของ broker ที่ SAN ตรงกับ address/ชื่อที่ Gateway ใช้ต่อ และ Gateway **ต้องตรวจ certificate ทุกครั้ง** —
  การกรองด้วย IP บน LAN ที่มีอุปกรณ์อื่นร่วมอยู่ ยืนยันตัวตนอะไรไม่ได้ (IP ปลอมได้) ต่างจาก tailnet ที่ตัวตนผูกกับ key
  (3) ย้ายสาย Gateway–Server ไป subnet ที่ไม่ซ้ำกับ Wi-Fi ของอาคาร (ทางแก้ที่ปิดทั้งสองปัญหาข้างบน) หรืออย่างน้อยปักเส้นทางไป Server
  ไว้ที่ขา Ethernet (host route) — ต้องใช้สิทธิ์ admin เจ้าของตัดสิน
  (4) ตรวจ network profile และ firewall ของ Gateway บนขา Ethernet ก่อนใช้งาน เพราะ service ที่ฟังทุก interface จะเห็นได้จากอุปกรณ์อื่นบนสายนั้นด้วย
- TLS ยังต้องใช้แม้อยู่ใน LAN (Contract: TLS 1.2+, ไม่มี 1883 บน LAN)
- **เวลา:** นาฬิกา Gateway ไม่ได้ sync ต่อเนื่อง (ตั้งวันละครั้ง เลื่อนราว 5 วิ/วัน)
  ⇒ ก่อนวัด latency ข้ามเครื่อง (U08) หรืออ้าง `clockQuality = SYNCED` ต้องตั้ง time sync ต่อเนื่องทั้งสองเครื่อง (ต้องใช้สิทธิ์ admin — เจ้าของตัดสิน)
- การเลือก transport เป็นของ Architect — ข้างบนคือข้อเสนอจากฝั่ง Gateway เท่านั้น
- address และชื่อ node จริงของ Gateway ไม่อยู่ในเอกสารนี้ — อยู่ในรายงาน local และใน `docs/ops/2026-12-11_ssh_tailscale.md` ที่เจ้าของสั่งให้เผยแพร่ไว้แล้ว

---

## 9. สิ่งที่ Gateway ต้องการจาก Server

1. **ยืนยัน binding ของลิฟต์**: `LIFT=n` ↔ `W-0n` ↔ UUID และ Gateway จะอ่าน binding นี้จากไหน (ข้อ 2)
2. **Contract ที่ใช้จริง**: version + tree hash + commit ที่ Server ยึด และสถานะ G-A (ข้อ 7)
3. **TEST MQTT endpoint**: address บน LAN (เจ้าของเลือก LAN แทน tailnet 11 ธ.ค.), port, MQTT version, CA certificate, ชื่อใน certificate
4. **Identity ของ TEST realm** จาก registry: `organizationId`, `testSiteId`, `simGatewayId`, `elevatorId` ของลิฟต์ทดสอบ,
   `producerId` + ขั้นตอน enrollment/`producerEpoch`, และ `clientId` ที่ให้ใช้
5. **Topic / ACL ที่ render แล้ว** สำหรับ principal ของ Gateway: topic string จริงใต้ `lms-sim/v2/…`, สิทธิ์ publish/subscribe,
   และค่า `origin` ที่ให้ใช้เมื่อ shadow ข้อมูลจริงภายใต้ TEST identity
6. **Application ACK**: เงื่อนไขและเวลาที่ ACK/NACK, key ที่ใช้ dedupe, ขนาด message สูงสุด, rate ที่รับได้
7. **วิธีส่ง credentials** นอก Git และนอกแชท, การหมุน, และรูปแบบที่ต้องการให้ Gateway เก็บ
8. **วิธีตรวจว่า Server พร้อม** โดยไม่ต้อง publish telemetry (เช่น TLS + CONNACK ด้วย TEST credentials)
9. **แหล่ง time sync** ที่ให้สองเครื่องใช้ร่วมกัน
10. **เป้าความทนต่อการหยุดของ Server**: ต้องเก็บ backlog ได้นานแค่ไหน และต้องการ backfill ประวัติย้อนหลังหรือไม่ — ใช้กำหนดขนาด outbox
11. **ช่องทางส่งหลักฐาน calibration** (เช่นข้อ 4) เข้า floor profile: รูปแบบ `calibrationEvidenceRef` ที่ Backend ต้องการ
12. **รูปแบบ fixture ที่ Server ต้องการ**: raw log แบบใน repo นี้ หรือ message ตาม Contract ที่แปลงจากมัน (อย่างหลังต้องมี decoder mapping ซึ่งเป็นงาน P1
    และต้องรู้ก่อนว่า Contract ฉบับไหน — ระหว่างนี้ให้ใช้ fixture ของ Contract เอง)

---

## 10. ข้อสังเกตสำหรับ Architect

- **โค้ดที่ process ของ Capture โหลดไว้ ≠ ไฟล์บนดิสก์ตอนนี้:** logger ทั้งสี่เริ่มก่อนที่ `lift_decode.py` จะเปลี่ยนสองครั้ง
  (`9280c99`, `7517e1f`) · โค้ดใหม่จะถูกใช้ตอน logger เริ่มครั้งถัดไป — ผ่าน import check และ `tests/test_lift_claim.py` บน tree ที่ deploy แล้ว
  แต่ยังไม่เคยมี logger จริงเริ่มด้วยไฟล์ชุดนี้
- **Known-good manifest ของ PRE-0 ล้าสมัย:** 5 จาก 7 ไฟล์ capture เปลี่ยนไปแล้วนับจาก `692acd1` (แก้ pid/port race, capture_status, lift_now,
  ตารางชั้น W-05) และ Scheduled Task ถูกเปลี่ยนเป็นแบบไม่ต้อง logon ⇒ ฐาน rollback ถือว่า **BLOCKED** จนกว่าจะมี manifest ใหม่ที่ได้รับอนุญาต
- **`millis()` ของบอร์ดยังไม่เคยวนบนบอร์ดจริง** และจะวนครั้งแรกภายในไม่กี่สัปดาห์ (วันที่ต่อบอร์ดอยู่ในรายงาน local)
  — logger มีเส้นทางรองรับและมี test แต่ยังไม่เคยทำงานกับ log จริง (fixture `clock_wrap`)
- **ข้อจำกัดของตัวถอดรหัสปัจจุบัน (test รายงานเป็น `info` ไม่ใช่ FAIL) — เป็นข้อกำหนดของ reader ใหม่:** นับแถวของบอร์ดผิดตัวเป็นของลิฟต์
  จนกว่าจะเจอ marker `wrong board` (fixture `identity_change`) · อ่านบรรทัดท้ายที่ยังไม่มี line end · อ่าน mask 14 หลักด้วย 13 หลักแรก (fixture `malformed_frame`)
- **การรีบูต Gateway ทิ้งช่วงว่างของข้อมูลไม่กี่นาที** (boot delay ของ task + การหาพอร์ตจาก identity)
- **`--listen` เป็น opt-in:** ถ้าเริ่ม `log_lift.py` ด้วยมือโดยไม่มี `--listen` มันจะส่งคำสั่ง debug ตัวอักษรเดียว (`a`/`w`/`e`) ไปที่บอร์ด
  (ไม่ใช่ตู้ลิฟต์ — firmware ไม่มี output) · launcher ใส่ `--listen --follow` ตายตัว แต่ข้อความแนะนำคำสั่งในโค้ดสามจุด
  (`compare_lifts.py`, `lift_health.py`, docstring ของ `log_lift.py`) และอีกหลายบรรทัดในเอกสารของ repo ยังไม่มี `--listen`
  · เครื่องมือมือถือที่เปิดพอร์ตหรือส่งคำสั่งไปบอร์ด (`monitor.py`, `scan_pins.py`, `selftest.py`, `probe_pin.py`, `lift_decode.py` เมื่อรันเป็นสคริปต์,
  `port_resolver.py`, `board_alive.py`, `rs485_check.py`) **ห้ามรันข้าง Capture ที่ทำงานอยู่**
- **`port_resolver.py` เปิดพอร์ตที่ว่างด้วยค่า default ของ pyserial** (DTR/RTS ถูกยกชั่วขณะก่อนลดลง) ต่างจาก logger ที่ตั้งให้ต่ำก่อนเปิด —
  เกิดเฉพาะพอร์ตที่ไม่มี logger ถือ และเฉพาะรอบ watchdog ที่มีลิฟต์หายไป
- **ตาราง phase เก่ายังอยู่และใช้ไม่ได้กับแผน v2.0:** `docs/workflow/PHASES.md` บน `main` ยังเป็นฉบับก่อน revise
  (P1 = "`lms_gateway_agent.py` … extends log_lift.py") และคำสั่ง `/phase` (`.claude/commands/phase.md`) อ่านตารางนี้แล้วเรียก
  `scripts/deploy-phase.ps1` และจบด้วย `git add -A` (ซึ่งจะกวาด log ของ Capture เข้า commit) — แผน v2.0 §11.1 ให้ sync ก่อนรัน phase ใด ๆ
  · **ห้ามรัน `/phase` จากตารางนี้**
  (CLAUDE.md §12–13 ของ repo นี้ก็ยังอ้าง "MQTT v1 / OpenAPI v1 / Schema v1")
- **ค่า debounce ในแผนไม่ตรงกับของจริง:** แผน v2.0 (B.3) และค่า default ของ `debounce_pins()` คือ hold 60 ms / settle 150 ms
  แต่เครื่องมือทุกตัวที่ใช้งานจริงส่ง 250 ms ต่อขา — 60 ms เคยทำให้ Lift 5 ได้จุดจอดผี 5 ครั้งในสามเดือน (`CLAUDE.md` §6.22)
  ⇒ ค่านี้ต้องตกลงและใส่ใน `signalConfigVersion` ก่อนงาน P1
- **freshness ของ shadow:** เกณฑ์ TEST/SIM ในแผนคือ stale ที่ 30 วิ แต่ลิฟต์จริงที่จอดนิ่งส่งแถวซ้ำทุก 60 วิ
  ⇒ ถ้า shadow ข้อมูลจริงเข้า TEST realm ด้วย config ของ SIM จะขึ้น STALE ทุกครั้งที่ลิฟต์จอด — ต้องระบุเกณฑ์ของ shadow stream
- **AGENTS.md §2.2 เรียกโฟลเดอร์ runtime ของ Edge ว่า "Production Dell"** — เครื่องที่ต่อกับลิฟต์จริงไม่ใช่ Dell;
  Dell คือเครื่อง Server · ควรแก้คำเรียกในเอกสารเพื่อไม่ให้สั่งงานผิดเครื่อง
- **fixture ชุดนี้และ test ของมันเขียนบนเครื่อง Gateway ในรอบ baseline** และผูกกับฟังก์ชันภายในของ `lift_now.py` —
  ใช้เป็นข้อมูลอ้างอิงบน branch รีวิวได้ แต่การ merge เข้า `main` เป็นการตัดสินใจของ Architect
- **ไม่ได้ตรวจในรอบนี้:** peak rate / ขนาดต่อ record / ปริมาณ backlog · นโยบายรีบูตและ Windows Update · ไฟสำรอง ·
  USB selective suspend · antivirus กับไฟล์ log · ผลของ reader ที่อ่านพร้อมกันต่อการเขียนของ logger
