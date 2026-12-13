# LAB NOTEBOOK — TCP Chat
## Software Requirements Specification — وثيقة مواصفات متطلبات البرمجيات

| البند | القيمة |
|---|---|
| الإصدار المستهدف | 1.0.0 |
| تاريخ الوثيقة | 2026-12-09 |
| مالك المشروع | Yahia Ahmed Awne Bulbul |
| الحالة | مواصفات تنفيذية؛ لم يبدأ التحقق من التنفيذ |
| التقنيات | Python standard library، asyncio streams، TCP/TLS، pytest، CLI |

> **مرجعية النطاق:** لم يُسترجع الكود الأصلي أو SRS لهذا المختبر. الاسم مؤكد فقط؛ جميع التفاصيل التالية تصميم مقترح لمختبر شبكات تعليمي قابل للتنفيذ، وليس وصفاً لنسخة سابقة.

# 1. الهدف والنطاق
تطبيق محادثة طرفية Client/Server متعدد المستخدمين لتعلم TCP streams، framing، concurrency، TLS، disconnects، heartbeat، والتحقق من الرسائل. خادم واحد، غرفة عامة واحدة، رسائل فورية، أسماء مستعارة، قائمة متصلين، سجل أحداث تشغيلي بلا محتوى. تشغيل افتراضي loopback، LAN فقط في مختبر مصرح. لا نقل ملفات، حسابات دائمة، رسائل خاصة، حفظ المحادثات، اكتشاف أجهزة، أو إنترنت عام. لا يدعي التطبيق E2EE؛ TLS يحمي النقل والخادم يقرأ الرسائل. الحسابات المستعارة ليست تحقق هوية حقيقية.

# 2. الاستخدام والقواعد
المشغل يبدأ الخادم بعنوان 127.0.0.1 ومنفذ 8765 قابل للتغيير ويحدد شهادة TLS ومفتاحها. المستخدم يشغل client ويثق بشهادة CA المختبر صراحة؛ يختار nickname من 3–24 حرفاً/رقماً/underscore ASCII (case-insensitive uniqueness)، يتلقى welcome ثم يرسل نصوصاً UTF-8 أو `/users` أو `/quit`. جميع المتصلين المؤهلين يرون message من اسم الخادم المعتمد، لا من حقل sender اختاره العميل. عند انقطاع أحدهم يحرر الاسم وتصل رسالة leave. لا إعادة إرسال تلقائية لمحتوى غير مؤكد بعد reconnect. ترتيب الرسائل عبر queue واحدة على الخادم؛ تسلسل server_seq يبدأ من 1 لكل تشغيل، client_msg_id يطابق ACK. ACK يعني قبول الخادم، لا قراءة المستلمين. المستخدم المتباطئ يفصل عند تجاوز queue محددة، دون حجب الآخرين. لا حفظ chat history؛ الرسائل السابقة لا تصل للمستخدم الجديد.

# 3. بروتوكول النقل
TCP stream بلا حدود رسائل؛ frame = 4-byte unsigned big endian length N ثم N bytes UTF-8 JSON. N بين 1 و8192، رفض قبل allocation الكبير. `readexactly` أو buffer parser يحل partial read وcoalesced frames؛ EOF أثناء frame خطأ اتصال. JSON object فقط، `v:1` و`type` إلزاميان، reject unknown/duplicate fields وNaN، validate Unicode، حظر control/ANSI escapes عند العرض. الحد النصي 1–1000 Unicode code points و≤4096 bytes، لا newline خام في العرض؛ الحد على frame مستقل. جميع timestamps UTC بصيغة ISO 8601.

| الاتجاه | type | الحقول |
|---|---|---|
| C→S | HELLO | v, type, nickname |
| S→C | WELCOME | v,type,session_id,nickname,server_time |
| C→S | CHAT | v,type,client_msg_id (UUID),text |
| S→C | MESSAGE | v,type,server_seq,sender,text,sent_at,client_msg_id |
| S→C | ACK | v,type,client_msg_id,server_seq |
| C→S | USERS | v,type,request_id |
| S→C | USERS_RESULT | v,type,request_id,nicknames |
| S→C | JOIN/LEAVE | v,type,nickname,server_seq |
| S↔C | PING/PONG | v,type,nonce |
| C→S | QUIT | v,type |
| S→C | ERROR | v,type,code,message,fatal |

حالات الاتصال `CONNECTED→HELLO_PENDING→ACTIVE→CLOSING→CLOSED`. HELLO خلال 5s، رسالة غير مسموحة قبل HELLO ترفض. HELLO duplicate يرفض. حد idle heartbeat 30s وpong خلال 10s؛ close graceful خلال 5s. خطأ framing/UTF-8/version fatal؛ text/rate limit غير fatal حتى تجاوز إساءة متكررة. `NICK_IN_USE,INVALID_FRAME,INVALID_MESSAGE,PROTOCOL_VERSION,RATE_LIMIT,SERVER_BUSY,HELLO_TIMEOUT` أكواد مستقرة. الحد 50 اتصالاً، 5 CHAT/s burst 10 لكل جلسة، output queue 64 frame، write timeout 5s، read timeout 10s للـ frame بعد بدء القراءة؛ لا ثقة بحدود الرسالة من عميل. dedup آخر 256 message IDs لكل جلسة؛ تكرار ID بمحتوى مطابق يعيد ACK فقط، مختلف يرفض.

# 4. المعمارية والواجهة
`src/tcpchat/{protocol,server,client,session,room,config,logging}.py`، `tests/{unit,integration}/`، `scripts/`، `docs/PROTOCOL.md`. asyncio task لكل اتصال، queue writer مستقلة، room dispatcher يوزع sequence بطريقة حتمية، membership registry محمي بقفل أو event-loop ownership؛ لا await بطيء تحت lock. تنظيف tasks في finally، writer.close()/wait_closed()، SIGINT/SIGTERM يوقف accept ثم يغلق الجلسات. CLI: `python -m tcpchat.server --host 127.0.0.1 --port 8765 --cert <path> --key <path>`؛ `python -m tcpchat.client --host localhost --port 8765 --ca <path> --name alice`. إنشاء CA وشهادة localhost مختبرية بسكربت محلي موثق مع SAN مطابق؛ private key permissions، لا commit. TLS 1.2+، hostname verification، لا disable certificate checks. وضع plaintext اختياري فقط loopback صريح `--insecure-local` للدرس، يظهر تحذير، غير مقبول في LAN. client يطبع `HH:MM sender: text` دون تسلسل ANSI من الطرف الآخر؛ `/help` و`/users` و`/quit`، unknown command خطأ محلي. Input/output concurrent دون فقد مدخلات؛ EOF ينهي الجلسة. no GUI في الإصدار الأول.

# 5. التشغيل والأمان
config validated: port 1024–65535، host، limits، TLS paths. لا كلمات مرور أو سجل chat، logs structured لأحداث connect/disconnect/rate/error دون raw text أو private key. لا حجب event loop بإدخال stdin؛ استخدام thread محدد أو async stdin مع shutdown موثق. tests تستخدم منافذ ephemeral وشهادات test، `localhost` فقط. threat model: malformed frame، slowloris، flood، spoof sender، TLS MITM، escape injection، تسريب موارد. المعالجة: frame limits/timeouts/rate/queues، server-assigned identity، trust CA/hostname، escaping، cleanup. CLI errors لا traceback غير مفلتر للمستخدم. دليل Wireshark اختياري داخل مختبر خاص: مقارنة نقل plaintext محلي مع TLS دون التقاط حركة الآخرين.

# 6. المتطلبات الوظيفية

كل متطلب إلزامي ضمن الإصدار المحدد، ومعيار القبول ملزم وقابل للاختبار.

| ID | المتطلب | معيار القبول |
|---|---|---|
| FR-01 | تشغيل خادم بإعدادات سليمة | يستمع ويعرض عنواناً صحيحاً، config غير صالح يرفض |
| FR-02 | Handshake HELLO | welcome باسم فريد، تكرار الاسم مرفوض |
| FR-03 | TLS | شهادة موثوقة وhostname صحيح؛ الشهادات غير الموثوقة ترفض |
| FR-04 | Frame encode/decode | الرسائل الجزئية والمجمعة تعاد كما هي |
| FR-05 | Broadcast | 3 عملاء يتلقون message واحداً بالترتيب نفسه |
| FR-06 | Server identity | sender لا يقبل من العميل، الاسم من session |
| FR-07 | ACK/idempotency | نفس ID لا يبث مرتين، اختلاف المحتوى يرفض |
| FR-08 | قائمة المستخدمين | الأسماء الحالية فقط، بعد خروج تختفي |
| FR-09 | Join/leave | إشعارات مرة واحدة، cleanup عند EOF |
| FR-10 | Validation | JSON غير صالح وحدود text/frame تُرفض بلا crash |
| FR-11 | Rate limits | flood يقيّد الجلسة دون تعطيل الآخرين |
| FR-12 | Heartbeat | عميل غير مستجيب يفصل ضمن الحد |
| FR-13 | Slow reader | queue الممتلئة تفصل العميل فقط |
| FR-14 | CLI commands | users/help/quit تعمل، unknown محلي |
| FR-15 | Shutdown | الخادم يغلق sockets/tasks دون معلقات |
| FR-16 | Logs | أحداث دون نصوص الرسائل أو أسرار |

# 7. المتطلبات غير الوظيفية

الأرقام أدناه أهداف هندسية مقترحة، وليست قياسات فعلية.

| ID | المتطلب | معيار القبول |
|---|---|---|
| NFR-01 | الأداء | 50 اتصالاً على 2 vCPU/RAM 2GB؛ 20 msg/s إجمالي، p95 delivery≤250ms loopback |
| NFR-02 | الموارد | frame≤8192، queue≤64 لكل عميل، peak RSS≤256MB في الحمل |
| NFR-03 | الاعتمادية | لا تسرب tasks/sockets بعد 100 reconnects |
| NFR-04 | TLS | منع hostname mismatch والـ CA غير الموثوقة |
| NFR-05 | قابلية الاستخدام | نص UTF-8 عربي يظهر صحيحاً في terminal داعم |
| NFR-06 | التشغيل | تثبيت وتشغيل على Linux؛ اختبار Windows إن أعلن دعمه |
| NFR-07 | الأمان | لا eval/pickle أو shell، لا escape injection، لا listen عام افتراضياً |
| NFR-08 | الاختبار | ≥85% line coverage للـ protocol/session/room مع حالات سلبية |

# 8. استراتيجية الاختبار والقبول

تُختبر الوحدات المعزولة أولاً، ثم التكامل الحقيقي، ثم رحلة الاستخدام الكاملة في بيئة نظيفة. تُحفظ بيانات الاختبار الاصطناعية في المستودع، وتُشغّل الاختبارات السلبية وحدود الإدخال وأخطاء الموارد.

| ID | الحالة | النتيجة المتوقعة |
|---|---|---|
| TC-01 | تشغيل 3 عملاء وإرسال عربي | message واحد للجميع وACK صحيح |
| TC-02 | تقسيم header/payload وإرسال frames مجمعة | parsing صحيح |
| TC-03 | طول 0/8193 وJSON list أو UTF8 غير صالح | fatal error/close |
| TC-04 | اسم مكرر بحالة أحرف مختلفة | NICK_IN_USE |
| TC-05 | sender spoof أو CHAT قبل HELLO | رفض |
| TC-06 | إعادة client_msg_id | لا رسالة ثانية |
| TC-07 | شهادة غير موثوقة/hostname mismatch | الاتصال يفشل |
| TC-08 | flood وslow reader | بقية العملاء مستمرون |
| TC-09 | قتل client فجأة | leave وتنظيف session |
| TC-10 | heartbeat timeout | فصل تلقائي |
| TC-11 | ANSI input | لا تنفيذ escape في الطرفية |
| TC-12 | SIGINT للخادم | clean shutdown |
| TC-13 | 50 اتصالاً وقياس latency | يحقق NFR أو يعلن FAIL |

يجب أن تحتوي مصفوفة القبول على جميع FR وNFR، ومسارات تنفيذها ومعرفات اختبارات التحقق ودليل النتيجة. لا تقتصر الاختبارات على الجدول أعلاه، فهو الحد الأدنى.

# 9. مراحل التنفيذ المتتابعة

1. بروتوكول وconfig وunit tests.
2. Server وsession وroom dispatcher؛ integration مع عميلين اصطناعيين.
3. CLI client وACK وcommands وheartbeat.
4. TLS وrate limits وtimeouts وgraceful shutdown.
5. اختبارات الحمل والأمان والرحلة النهائية ودليل المختبر.

لا تُغلق مرحلة حتى تنجح اختبارات قبولها وتُوثق القيود. لا يُنقل الفشل إلى مرحلة لاحقة من دون توثيق وتعديل الخطة.

# 10. تعريف الإنجاز بنسبة 100%

الإنجاز يعني تنفيذ واختبار جميع المتطلبات الإلزامية في نطاق الإصدار 1.0.0، لا ضمان خلو المنتج من كل عيب مستقبلي. الحالات المعتمدة: NOT STARTED، IMPLEMENTED (لم يتحقق بعد)، PASS، FAIL، NOT EXECUTED. النسبة = عدد FR وNFR التي اجتازت كل اختبارات قبولها ÷ إجمالي FR وNFR × 100. لا يُعلن 100% إن بقي اختبار إلزامي غير منفذ أو فاشل، أو إن لم تتحقق إحدى بوابات التسليم.

بوابات التسليم: تشغيل من بيئة نظيفة وفق README؛ اجتياز الاختبارات الوظيفية والسلبية والأمنية الملائمة؛ التحقق من مخرجات الاستخدام الفعلية؛ عدم وجود عيب مانع معروف؛ اكتمال التوثيق؛ أرشيف مصدر قابل لإعادة البناء. لا تُختلق نتائج ولا يُستبدل الاختبار التشغيلي بفحص الصياغة.

# 11. التسليمات

- المصدر وملف pyproject.toml وlock أو requirements مثبتة.
- مواصفة بروتوكول wire-level وأمثلة frames آمنة ودليل إنشاء شهادات المختبر.
- تسجيل رحلة 3 عملاء (مخرجات اصطناعية) وتقرير اختبار TLS والحمل.
- `README.md` و`docs/SRS.md` و`docs/ARCHITECTURE.md` و`docs/TEST_REPORT.md` و`docs/ACCEPTANCE_MATRIX.md`، مع الإصدارات المثبتة ونتائج الأوامر والقيود.
- أرشيف الإصدار أو tag `v1.0.0`، وسجل التغييرات و`SHA256SUMS`، دون أسرار أو بيانات حقيقية أو ملفات build غير لازمة.

# 12. المراجع التقنية

- Python asyncio streams: https://docs.python.org/3/library/asyncio-stream.html
- Python ssl: https://docs.python.org/3/library/ssl.html — TCP RFC 9293: https://www.rfc-editor.org/rfc/rfc9293

---
**نهاية الوثيقة.**

---

## Implementation notes for rawiya 1.0.0 (added by the build, not part of the original SRS)

The owner's standing rule for every LAB NOTEBOOK project is: avoid well-known names and predictable
defaults, so the system is hard to guess. Where the SRS gives an example that is also an easy guess,
the build departs from it as follows. Each change is stricter than the SRS, never looser.

| SRS text | rawiya 1.0.0 | Why |
|---|---|---|
| package `src/tcpchat/…`, `python -m tcpchat.server` | package `src/rawiya/…`, `python -m rawiya.server` | well-known project name avoided |
| port 8765 (changeable) | no default: `--port` is required, 1024–65535, or `auto` for a random free port that is printed | 8765 is a common example port |
| `--name alice` | test and example names are `nadia_k7`, `tariq_q2`, `selma_x9`; 29 reserved names (admin, server, system, root, moderator, …) are refused in any case | impersonation and guessable names |
| "create a lab CA and localhost certificate" | CA and server CN carry a random 10-hex suffix; EC P-256; keys mode 600; the server refuses a key readable by group or others | no shared, guessable lab identity |
| "LAN only in an authorised lab" | wildcard addresses (0.0.0.0, ::) are always refused; a non-loopback address needs `--allow-lan` and must be private; public addresses are refused | no public listen by mistake |
| "control/ANSI escapes blocked on display" | blocked on display (client) and also refused on input (server rejects Cc and bidi-override characters with a soft `INVALID_MESSAGE`) | defence in depth |

Everything else follows the SRS as written: frame format and limits, message types and fields, error
codes, state machine, all timeouts and limits, TLS 1.2+, `--insecure-local`, client output format and
commands.
