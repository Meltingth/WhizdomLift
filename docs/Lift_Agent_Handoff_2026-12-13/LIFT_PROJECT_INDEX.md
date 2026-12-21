# Lift • แผนที่งาน WhizdomLift และ LMS-NG

ตรวจ GitHub วันที่ 13 ธันวาคม 2026 · ชุดอ้างอิง `LIFT-20261213` · [ชุดพรอมต์ภาษาไทย A–D](Codex_Lift_5_Tools_Prompts_TH.md)

**เริ่มที่นี่เมื่อเปลี่ยนเครื่องหรือ Agent** เปิดไฟล์ตาม commit ในตารางก่อนค้นในโฟลเดอร์ปัจจุบัน เพราะรายงานกับ source อยู่คนละสาขา เครื่องที่มี repo เดียวเริ่มตรวจฝั่งตัวเองได้ทันที ใช้รายงานส่งกลับในคู่มือเพื่อจับคู่กับอีกฝั่ง

| ผู้รับงาน | เปิดอะไรเป็นอันดับแรก | ผลรอบแรก |
|---|---|---|
| เครื่อง 1 · Gateway ต่อกับลิฟต์ | E1 และ E2 ใช้ B-G | หลักฐาน Capture และที่มาของ Viewer เท่าที่อ่านได้ |
| เครื่อง 2 · Windows 11 Server และ HUD | L1 และ L2 ใช้ B-S | แยกจอจำลอง การทดสอบย้อนหลัง จอ Viewer และ Backend ที่ยังต้องพิสูจน์ |
| ผู้ประสานงาน · บน DEV หรือแชตที่เจ้าของเลือก | B-M กับผล B-G และ B-S | ตารางเทียบรุ่น ข้อขัดแย้ง และงานถัดไปหนึ่งเรื่อง |

ผู้ประสานงานเป็นบทบาท กำหนดผู้ดูแลคิวคนเดียวได้โดยไม่ต้องเพิ่มเครื่องที่สาม คำว่า Dell ในแผนเดิมไม่ได้ยืนยันว่า Windows 11 ที่เปิดอยู่เป็น Production ให้ตรวจบทบาทจริงแยกจากตำแหน่งโฟลเดอร์

## รุ่นที่ตรวจพบและตำแหน่งอ่าน

| รหัส | repo / สาขา | SHA ที่ตรึงสำหรับอ่านและทดสอบซ้ำ | สิ่งที่อยู่ในรุ่นนี้ |
|---|---|---|---|
| L1 | lms-ng · `codex/frontend-hud` | `7defb01030d54d0053395779888238f60073a220` | ฐานจอจำลองและชุดเตรียม SQL ก่อนเพิ่มคู่มือนี้ สาขาเริ่มต้น ณ วันตรวจ |
| L2 | lms-ng · `codex/frontend-gateway-viewer` | `7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8` | สืบจาก L1 มีจอแยกและการทดสอบข้อมูลสังเคราะห์เพิ่ม 2 commits |
| E1 | WhizdomLift · `main` | `2278d3c4dac62594496f4c6afd7a391ea2d07e1c` | แผนหลักและตัวถอดรหัส มีงาน `feat/ssh-lan-peer` รวมแล้ว ตรวจบริการที่ติดตั้งแยกต่างหาก |
| E2 | WhizdomLift · `feat/gateway-baseline-handoff` | `183eeb2a0900522c5e85d1f699951da68c46595a` | รายงาน Gateway และ fixture สังเคราะห์ 13 ชุด ยังแยกจาก E1 |
| E3 | WhizdomLift · `feature/lms-ng-revise-v2` | `96da07d90d6105c76d49647d88d246fa71577a8b` | สำเนา Contract draft.3 สำหรับเทียบที่มาเท่านั้น ยังแยกจาก E1 |

SHA ในตารางเป็นหลักฐานย้อนหลังที่ใช้ซ้ำได้ ให้บันทึก SHA ล่าสุดของแต่ละสาขาแยกต่างหาก การเพิ่มเอกสารบนสาขาหลักของ HUD ทำให้ HEAD ขยับได้ ตรวจ diff ก่อนสรุปว่าโค้ดที่ใช้ทดสอบเปลี่ยน ห้ามเปลี่ยนรุ่นที่กำลังรันตามสาขาโดยอัตโนมัติ

### อ่านฝั่ง Gateway

- E1 · [กติกา](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/AGENTS.md) · [แผน v2](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/docs/LMS_NG_Revised_Implementation_Plan_v2_0.md) · [ลำดับ Phase](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/docs/PHASES_REVISED.md) · [Test Matrix](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/docs/TEST_MATRIX.md) · [ข้อกำหนด QA/HUD](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/docs/LMS-NG%20Codex%20QA%2C%20Audit%20and%20Frontend%20Development%20Mandate.md)
- E1 · [lift_now.py](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/lift_now.py) และ [lift_decode.py](https://github.com/Meltingth/WhizdomLift/blob/2278d3c4dac62594496f4c6afd7a391ea2d07e1c/lift_decode.py) เป็นแหล่งอ่านโค้ด ห้ามทดลองเปิดพอร์ตหรือรัน logger เพื่อค้นหาอุปกรณ์
- E2 · [รายงานส่งต่อ 11 ธ.ค.](https://github.com/Meltingth/WhizdomLift/blob/183eeb2a0900522c5e85d1f699951da68c46595a/docs/handoff/2026-12-11_gateway_baseline_handoff.md) ดูข้อ 4, 7, 9, 10 · [ชุดทดสอบสังเคราะห์](https://github.com/Meltingth/WhizdomLift/blob/183eeb2a0900522c5e85d1f699951da68c46595a/tests/fixtures/capture_log/README.md)
- E3 · [แหล่งที่มาของสำเนา Contract](https://github.com/Meltingth/WhizdomLift/blob/96da07d90d6105c76d49647d88d246fa71577a8b/contracts/SOURCE.md) ห้ามนำมาแทน Contract ใน L1 หรือสรุปว่า E1 ใช้ draft.3

### อ่านฝั่ง Windows 11 Server และ HUD

- L1 · [กติกา](https://github.com/Meltingth/lms-ng/blob/7defb01030d54d0053395779888238f60073a220/AGENTS.md) · [แผนงานและเงื่อนไข](https://github.com/Meltingth/lms-ng/blob/7defb01030d54d0053395779888238f60073a220/docs/frontend/OPERATIONAL_READINESS_PLAN_2026-10-04.md) · [แบบจอและเกณฑ์ความสด](https://github.com/Meltingth/lms-ng/blob/7defb01030d54d0053395779888238f60073a220/docs/design/HUD_SPEC_V2.md) · [ข้อพบที่ยังค้าง](https://github.com/Meltingth/lms-ng/blob/7defb01030d54d0053395779888238f60073a220/docs/frontend/FRESHNESS_CORRECTION_REVIEW.md) · [ทดสอบ SQL](https://github.com/Meltingth/lms-ng/blob/7defb01030d54d0053395779888238f60073a220/scripts/database/README.md)
- L2 · [ผล bootstrap บน Windows 11](https://github.com/Meltingth/lms-ng/blob/7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8/docs/frontend/2026-12-13/BOOTSTRAP_GITSAFE.md) · [แผน Gateway → HUD และผล replay](https://github.com/Meltingth/lms-ng/blob/7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8/docs/frontend/2026-12-13/GATEWAY_HUD_PLAN_GITSAFE.md) · [ข้อเสนอ TEST stack](https://github.com/Meltingth/lms-ng/blob/7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8/docs/frontend/2026-12-13/plan/TEST_STACK_PLAN_GITSAFE.md)
- L2 · [คู่มือจอ Gateway](https://github.com/Meltingth/lms-ng/blob/7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8/apps/web/gateway/README.md) · [ทดสอบ replay ด้วย repo เดียว](https://github.com/Meltingth/lms-ng/blob/7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8/apps/web/tests/gateway-replay/README.md) · [ตัวอ่านข้อมูลบนจอ](https://github.com/Meltingth/lms-ng/blob/7900c8c1aebe3ce1cdaf45e66df007e64a3bf2e8/apps/web/src/gateway/observations.ts)

## แยกสิ่งที่หน้าจอแต่ละแบบพิสูจน์ได้

| สิ่งที่ตรวจ | ข้อมูลและหลักฐาน | ขอบเขตที่ยังไม่ได้พิสูจน์ |
|---|---|---|
| จอหลัก L1/L2 | `createSimulatedRuntime` ใช้ fixture จำลอง 5 ช่อง โหมด TEST/DEMO ปกติ dev ใช้ loopback 5173 และ preview 4173 | สถานะลิฟต์จริง การเชื่อมต่อ Server และการเปิดอัตโนมัติหลังเข้าสู่ Windows |
| Replay L2 | บอร์ดจำลอง 9 → S-01 ผ่าน WebSocket ภายในเครื่อง 1 snapshot + 31 deltas ในชุดทดสอบ | การส่งข้ามเครื่อง การเขียน DB และการวัดความหน่วงจริง การเทียบ decoder เพิ่มต้องใช้ E1 กับ fixture E2 |
| จอ Gateway L2 | หน้าแยก 4174 ใช้ `GET /api/now` ทาง loopback 8765 ผ่านช่องทางที่ต้องได้รับอนุญาตก่อน อ่านค่าล่าสุดราวทุก 2 วินาที | ที่มาของโปรแกรม HTTP ฝั่ง Gateway ต้องยืนยันแยกจาก CLI ของ E1 การอ่าน snapshot อาจพลาดช่วงสั้น และ beacon ไม่ยืนยันเวลาอ่านตำแหน่ง |
| ระบบตามแผน | Gateway → คิวถาวร → MQTT → Backend → PostgreSQL → REST / WebSocket → HUD | ยังต้องพิสูจน์การส่งครบ การกันซ้ำ การยืนยันหลัง DB commit การกู้คืนและการตรวจรับจริง MQTT PUBACK อย่างเดียวไม่ยืนยันการบันทึก |

พอร์ตทั้งหมดเป็นจุดอ้างอิงจาก source ให้ยืนยันบริการ เจ้าของ และขอบเขตก่อนใช้จริง `127.0.0.1` หมายถึงเครื่องที่รันคำสั่งแต่ละเครื่อง ข้อเสนอ endpoint ในแผน TEST ไม่ใช่ปลายทางที่เปิดรับข้อมูลแล้ว

**ทดลองใบงาน C บน DEV วันที่ 13 ธ.ค. 2026** ใช้สำเนา L2 แยกจาก checkout เดิม ติดตั้งตาม lockfile จาก npm registry หลังพบว่าแคชขาด `fast-uri@3.1.7` ผล `npm test` ผ่าน 150/150 ใน 13 ไฟล์ รวมชุด replay แล้ว การเรียก mock HTTP แยกผ่าน 3/3 และ build ทั้งจอหลักกับจอ Gateway ผ่าน จอหลักยังมีคำเตือนขนาด JavaScript 533.48 kB การทดลอง polling กับข้อมูลสมมติ 26 ช่วงพบว่าพลาด 4–5 ช่วง ผลนี้ใช้เทียบวิธีทดสอบใน DEV เท่านั้น รอบนี้ไม่ได้ทดสอบเบราว์เซอร์ เครื่องหน้างาน การเชื่อมผ่านเครือข่ายจริง หรือ PostgreSQL

## ข้อขัดแย้งที่ต้องคงไว้จนกว่าจะมีหลักฐานใหม่

1. L1 และ L2 ใช้ `2.0.0-draft.2` ที่ freeze ไว้ มี 38 ไฟล์ตามวิธีนับของ `scripts/contracts-hash.ps1` และ hash `sha256:ed2414fb8e830a9c281499c9a5cff8ba441668acb5b98fbb2265a6da5e4d18b3` สถานะ DRAFT คง C01 FAIL, ui-enums คนละเวอร์ชัน และ advisory ของ Ajv ที่ root ห้ามแก้เพื่อให้ผ่านการตรวจ
2. E3 ระบุ `2.0.0-draft.3` มี hash ตาม SOURCE.md `sha256:b760b68a99a7490ec1d8f75d11de2f3ae22a943d67b4a06f3656e8e78ed7b249` อ้างถึง source `1fbff8e04f4713d848685a2d6502b0cb9ec6ae4d` ต้องตรวจว่าเข้าถึง source ได้จริงก่อนอ้างผลแหล่งที่มา เก็บ draft ทั้งสองแยกกัน ห้าม sync, สร้าง tag อนุมัติ หรือแทนที่ bytes เอง
3. รายงาน 13 ธ.ค. ระบุว่า PostgreSQL execution ยัง NOT_RUN มีจุดตรวจเรื่อง version ใน migration, seed ซ้ำ, ขอบเขต partition สิ้นสุดก่อน 1 ธ.ค. 2026 และ TEST seed 3 ตัวเทียบกับจอ 5 ช่อง ต้องแยกจากจำนวนช่องที่ Gateway มีหลักฐานจริง
4. W-04 ไม่เปิดติดตามอัตโนมัติ ข้อมูลชั้นใหม่ของ W-05 ใน Edge รอ Backend ยืนยัน profile รหัส 3–46 ยังต้องคง UNKNOWN ใน LMS-NG เมื่อไม่มีหลักฐานที่อนุมัติ ภาพประตูแสดงตาม motion เท่านั้น
5. แยกเวลา state, frame, heartbeat และ WebSocket ของ Platform โดย SIM stale ที่ 30 วินาที, REAL state stale ที่ 90, transport AGING ที่ 75 และ NO_RXTX ที่ 90, heartbeat OFFLINE ที่ 30 เมื่อ WS หลุดแสดง SERVER_DISCONNECTED และหยุดการเคลื่อนที่ทันที การ reconcile ทุก 15 วินาทีไม่ต่ออายุข้อมูล การค้าง 10 วินาทีใน Viewer เป็นเกณฑ์ของ snapshot ที่จอแยกเท่านั้น

## แผนงานสำหรับผู้ประสานงาน

รหัสด้านล่างใช้สื่อสารระหว่างเครื่อง ให้จับคู่กับงานเดิมก่อนเพิ่มในคิว รหัสนี้ไม่มีผลเปลี่ยนสถานะ Gate หรือรหัส Beads จริง

| งาน | ผู้ทำและเกณฑ์จบ | สิ่งที่ต้องมี |
|---|---|---|
| LIFT-01 | Gateway และ Server ส่งหลักฐานคนละชุด ผู้ประสานงานจับคู่ source / build / runtime พร้อมส่วนที่ยัง UNKNOWN | เริ่ม B-G และ B-S ได้พร้อมกัน |
| LIFT-02 | DEV เทียบผู้ส่งกับผู้รับ Viewer รายฟิลด์ จัดหลักฐานแยกจาก replay และระบบตามแผน | อ่าน L2 ได้ ตรวจส่วนที่ขาดแยกจากผลยืนยันบน Gateway |
| LIFT-03 | DEV จัดรายการต่างของ Contract และคำตัดสินที่ต้องการ ตรวจ candidate แยกโดยผู้ตรวจอิสระ | เตรียมได้จากหลักฐานเดิม การออกรุ่นใหม่ต้องมีขอบเขตที่อนุญาต และต้องมี SHA, base, version, hash, vendored SHA จริงก่อน audit |
| LIFT-04 | TEST ตรวจ PostgreSQL 16 ในฐานทิ้งได้ที่ระบุชัด ตรวจ migration, seed ซ้ำ, IDs, constraints, rollback และรันใหม่จากศูนย์ | เตรียมออฟไลน์ได้ การรันจริงต้องยืนยันสิทธิ์ เครื่อง ฐาน และชุด SQL ก่อน นำผลกับ LIFT-03 เข้า G-A |
| LIFT-05 | P0-SERVER และ P1-OFFLINE ทำคู่ขนานได้ ตามด้วย P1-SHADOW และ P2-TEST + HUD-CORE ตรวจครบเส้นทาง รวมสิทธิ์ การกู้คืนและแจ้งเตือน | หลัง G-A และตรง dependency ใน PHASES_REVISED ตรวจ Windows 11 ที่เป็น Server และจอเดียวกันทั้ง Full HD/4K และพฤติกรรมหลัง sign-in เมื่ออยู่ในขอบเขต |
| LIFT-06 | ตรวจ G-U → G-C หนึ่งลิฟต์พร้อม rollback → G-R ขยายรายตัว → P6 และ G-H | ใช้หลักฐาน P2 และ Shadow รวมทั้งวิธีหยุดและกู้คืนเฉพาะหนึ่งตัว งานประวัติ Analytics Alarm Center และ Presentation ทำตาม Phase ที่เกี่ยวข้อง |

ผู้พัฒนาต้องแยกจากผู้ตรวจอิสระ เจ้าของโครงการตัดสิน Gate หลัง Architect review ใช้หลักฐานตรงรุ่นเสมอ เอกสารเก่าใน WORKFLOW_STATE, รายงาน bootstrap, คิวงาน และการ push แต่ละรายการยืนยันได้เฉพาะสิ่งที่บันทึกในรอบนั้น ก่อนเปิดงานใหม่ให้ตรวจผลตัดสินล่าสุดที่ระบุขอบเขตชัดเจน
