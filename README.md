# Adasa AI — Telegram tool-post publishing kit

حزمة لإعداد ومراجعة منشورات عربية تعليمية لأدوات الذكاء الاصطناعي، مع فحص حدود Telegram وطابور مجدول وآمن للنشر.

## الحالة الحالية

- مسودات البرمجة العشر السابقة في `publishing/drafts/telegram_tools_2026-12-12.json`؛ جميعها `draft` وغير معتمدة.
- مسودات R8 العشر (الأدوات 12، 14، 55، 62، 144، 155، 186، 317، 323، 328) في `publishing/drafts/`، ولكل أداة مذكرة تحقق ومقارنة مستقلة بخمسة بدائل في `publishing/research/`؛ راجع [فهرس البحث](publishing/research/README.md).
- اجتازت المسودات فحص البنية والمراجع وحدود Telegram، واجتازت الاختبارات. هذا لا يثبت صحة كل ادعاء ولا يمثل موافقة تحريرية؛ جميعها `draft` و`approved_for_publication: false`.
- أكد المستخدم أن المقصود بـSibyl AI هو أداة ذاكرة وكلاء البرمجة الحالية؛ حقل الميزات الروحاني في R8 يحتاج تصحيحًا عند تحديث قاعدة البيانات. مسار SEO GPT الرسمي صُحح في المسودة مع توثيق رابط السجل المختلف.
- توجد 10 رسائل مرشحة من R8 كمسودات غير معتمدة في `publishing/drafts/`. الطابور `publishing/queue/telegram_hourly_queue.json` فارغ حتى يراجع المستخدم نصوصها ويوافق صراحةً على المجموعة المحددة؛ طلب تشغيل الـworkflow وتحديث الأسرار لا يُعد موافقة تحريرية على النصوص. لم يُرسل أي منشور.
- أفاد المستخدم بتحديث سرّي البوت ومعرّف القناة. لم نقرأ قيم الأسرار؛ فشل `gh secret list` بصلاحية 403.

## تحقق محلي آمن

```bash
python publishing/scripts/validate_drafts.py
python publishing/scripts/validate_publish_queue.py
python -m unittest discover -s publishing/tests -v
```

الفحوص والاختبارات لا ترسل إلى Telegram. `publish_due_post.py` يعمل بوضع dry-run افتراضيًا؛ يرسل فقط مع `--live` ووجود منشور معتمد مستحق في الطابور. لا تشغّل وضع الإرسال للاختبار.

## الحماية والأسرار

يعمل النشر المجدول كل ساعة بتوقيت UTC بعد وجود الـworkflow على الفرع الافتراضي، لكنه لا يرسل شيئًا ما دام الطابور فارغًا. أفاد المستخدم بتحديث `TELEGRAM_BOT_TOKEN` و`TELEGRAM_CHANNEL_ID` في GitHub Actions؛ لم تُقرأ قيمهما. لا تضع رمز البوت في Git أو ملفات `.env` أو `pipeline/config.json`؛ هذه المسارات مستثناة في `.gitignore`. لم يُفعّل Workflow النشر على `main`.

راجع [`publishing/README.md`](publishing/README.md) للاطلاع على شروط الطابور والجدولة والمراجعة.
