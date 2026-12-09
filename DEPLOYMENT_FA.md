# راهنمای سادهٔ استقرار Breakout V1 Dynamic در حالت شبیه‌سازی داخلی

## مدل فعلی سیستم

سیستم دیگر برای بازکردن یا مدیریت پوزیشن به Bitget Demo متصل نمی‌شود و هیچ سفارش واقعی یا دمو ارسال نمی‌کند. موتور فقط دادهٔ عمومی کندل‌های Binance Spot را می‌خواند، استراتژی ۴ساعته را اجرا می‌کند و پوزیشن‌ها را در دفتر شبیه‌سازی داخلی ذخیره می‌کند.

**برای اجرای Bot هیچ API Key صرافی لازم نیست.** مسیر فعال Bot فقط به GitHub Actions، Google Apps Script/Sheets و در صورت فعال بودن اعلان‌ها به Telegram نیاز دارد.

## ۱) GitHub Secrets

در مخزن Gust12034/breakout-v1-cloud-runner از مسیر Settings → Secrets and variables → Actions → Secrets این Secretها را تنظیم کن:

| Secret | کاربرد |
|---|---|
| BOT_BUNDLE_PASSPHRASE | بازکردن موقت payload رمزگذاری‌شده در Runner |
| GOOGLE_APPS_SCRIPT_URL | آدرس Web App فعال Apps Script که به /exec ختم می‌شود |
| CONTROL_PLANE_TOKEN | توکن دسترسی Python به Apps Script |

هیچ‌کدام از این مقادیر را در چت، لاگ عمومی یا GitHub Variables قرار نده. برای Bot نیازی به BITGET_DEMO_API_KEY، BITGET_DEMO_API_SECRET یا BITGET_DEMO_API_PASSPHRASE نیست.

## ۲) به‌روزرسانی Google Apps Script

در پروژهٔ Apps Script متصل به Google Sheet:

1. محتوای کامل فایل موجود Code.gs را با google-apps-script/Code.gs همین مخزن جایگزین و Save کن.
2. از Deploy → Manage deployments، Web App فعلی را Edit کن، New version را انتخاب و Deploy کن. Deployment موجود را ویرایش کن تا URL /exec فعلی ثابت بماند.
3. محتوای google-apps-script/CloudScheduler.gs را در یک فایل جداگانه با نام CloudScheduler.gs قرار بده و Save کن. آن را روی Code.gs کپی نکن.
4. Script Properties موجود را حفظ کن. این Propertyها باید تنظیم باشند:

| Script Property | کاربرد |
|---|---|
| SPREADSHEET_ID | شناسه Google Sheet |
| CONTROL_PLANE_TOKEN | همان توکن GitHub Secret |
| TELEGRAM_BOT_TOKEN | توکن ربات تلگرام (فقط اگر اعلان می‌خواهی) |
| TELEGRAM_CHAT_ID | شناسه چت مقصد (فقط اگر اعلان می‌خواهی) |
| B1D_GITHUB_TOKEN | GitHub Fine-grained token با دسترسی Actions: Read and write |
| B1D_GITHUB_OWNER | Gust12034 |
| B1D_GITHUB_REPO | breakout-v1-cloud-runner |
| B1D_GITHUB_REF | main |
| B1D_BOT_WORKFLOW | bot.yml |
| B1D_MONITOR_WORKFLOW | position-monitor.yml |

5. در Apps Script تابع testBreakoutGitHubConnection را اجرا کن و مطمئن شو نتیجه ok: true است.
6. سپس یک‌بار installBreakoutCloudScheduler را اجرا کن. برای بررسی وضعیت از getBreakoutCloudSchedulerStatus استفاده کن.

**نکته:** بعد از هر تغییر در Code.gs باید Web App را با نسخهٔ جدید Deploy کنی. تغییر CloudScheduler.gs به‌تنهایی نیاز به Deploy مجدد Web App ندارد؛ فایل را Save کن.

## ۳) GitHub Variables

از Settings → Secrets and variables → Actions → Variables تنظیمات زیر را ایجاد یا بررسی کن:

| Variable | مقدار پیش‌فرض | توضیح |
|---|---:|---|
| PAPER_TRADING_ENABLED | true | فعال‌بودن ثبت معاملات شبیه‌سازی |
| PAPER_INITIAL_CAPITAL | 10000 | سرمایهٔ اولیهٔ دفتر Paper؛ فقط هنگام ایجاد دفتر جدید |
| PAPER_SLIPPAGE_BPS | 10 | لغزش فرضی هر سمت معامله بر حسب basis point |
| CALM_MARKET_FILTER_ENABLED | true | فعال‌بودن فیلتر سراسری Calm Market |
| CALM_MARKET_ADX_MAX | 25.0 | BTC Daily ADX باید به‌طور سخت‌گیرانه کمتر از این مقدار باشد |
| CALM_MARKET_MAX_ABS_30D_RETURN_PCT | 10.0 | قدر مطلق بازده ۳۰روزه BTC نباید از این درصد بیشتر باشد |
| ANALYZE_TOP_COINS | true | بررسی Universe از نمادهای فعال فهرست رتبه‌بندی‌شده |
| TRADE_TOP_COINS | true | اجازهٔ بررسی ورود برای نمادهای همان Universe |
| TOP_COINS_COUNT | 100 | سقف نمادهای منتخب |
| LEN_N | 48 | طول کانال Donchian |
| V1D_VOL_MULT | 1.5 | ضریب فیلتر حجم |
| V1D_ADX_MAX | 0.0 | صفر یعنی فیلتر ADX روزانهٔ نماد خاموش است |
| ENABLE_LONGS | true | فعال‌بودن سیگنال Long |
| ENABLE_SHORTS | true | فعال‌بودن سیگنال Short |
| ATR_K | 2.5 | ضریب فاصله حدضرر ATR |
| V1D_EXIT_MODE | Chandelier + BE | روش مدیریت خروج |
| V1D_BE_AT | 1.0 | آستانه فعال‌شدن Break-even بر حسب R |
| V1D_TRAIL_M | 4.0 | ضریب ATR برای Chandelier |
| V1D_DON_M | 20 | طول Donchian برای خروج Donchian |
| RR | 2.0 | نسبت سود به ریسک در حالت Fixed RR |
| MAX_NEW_ENTRIES_PER_RUN | 4 | سقف ورود شبیه‌سازی در هر اجرای Bot |
| RISK_PER_POSITION_PCT | 6.5 | بودجهٔ ریسک نظری هر پوزیشن |
| PORTFOLIO_MAX_NOTIONAL_X | 9.0 | سقف مجموع ارزش اسمی پوزیشن‌های باز نسبت به Equity |

این تنظیمات ریسک صرفاً برای محاسبهٔ حجم در دفتر شبیه‌سازی استفاده می‌شوند. مقادیر فعلی 6.5% ریسک برای هر پوزیشن و حداکثر ۷ پوزیشن، از نظر ریسک نظری بسیار تهاجمی‌اند؛ هرچند هیچ سرمایه‌ای به صرافی ارسال نمی‌شود. سقف Notional کل نیز بین جایگاه‌های باز تقسیم می‌شود.

فیلتر Calm Market به‌صورت پیش‌فرض فعال است و روی آخرین ۳۱ کندل کامل روزانهٔ BTCUSDT محاسبه می‌شود. اگر ADX روزانهٔ BTC کمتر از ۲۵ و قدر مطلق بازده ۳۰روزه حداکثر ۱۰٪ باشد، ورودهای جدید مجازند. اگر داده ناکافی، قدیمی یا دارای شکاف باشد، سیستم برای ورودهای جدید Fail-Closed عمل می‌کند؛ مدیریت پوزیشن‌های باز همچنان ادامه دارد. این فیلتر سراسری است و شروط Pine را تغییر نمی‌دهد.

## ۴) اجرای اولیه و بررسی نتیجه

1. در GitHub به Actions برو.
2. Workflow با نام Breakout V1 Dynamic Internal Paper Simulation Bot را انتخاب کن و یک‌بار Run workflow بزن.
3. در اجرای موفق، مرحلهٔ ساخت payload رمزگذاری‌شده باید تمام شود و سپس آزمون‌های آفلاین اجرا شوند.
4. پس از استقرار، Workflow Bot را دستی اجرا کن و خروجی آن را بررسی کن.
5. در Google Sheet این تب‌ها را بررسی کن:
   - BotState: وضعیت پایدار و دفتر کامل شبیه‌سازی
   - Events: سیگنال‌ها، ورود، به‌روزرسانی حدها، خروج و خلاصه اجرا
   - Positions: تاریخچهٔ هر پوزیشن، وضعیت OPEN/CLOSED و PnL مدل
6. در Telegram می‌توانی از /status و /positions استفاده کنی. تنظیم اعلان‌ها با /notifications، /notify market off و /notify market on انجام می‌شود.

اگر Telegram اعلان نمی‌فرستد، اول از همه نسخهٔ جدید Code.gs را Deploy کن و Script Properties مربوط به توکن و Chat ID را بررسی کن. توکن یا Chat ID کامل را در پیام یا لاگ عمومی قرار نده.

## ۵) نحوهٔ کار شبیه‌سازی و زمان‌بندی

- سیگنال فقط بر اساس آخرین کندل کامل ۴ساعته ارزیابی می‌شود.
- قیمت ورود فرضی، Open اولین کندل ۴ساعتهٔ بعد از کندل سیگنال است و لغزش نامساعد به آن اعمال می‌شود.
- حدضرر و حدسود با High/Low/Open کندل‌های بسته‌شدهٔ ۴ساعته بررسی می‌شوند؛ قیمت لحظه‌ای یا Ticker به‌صورت مداوم دریافت نمی‌شود.
- اگر یک کندل هم حدضرر و هم حدسود را لمس کند، خروج با حدضرر ثبت می‌شود تا نتیجه بیش از حد خوش‌بینانه نباشد.
- اگر قیمت بازشدن کندل از حدضرر عبور کرده باشد، Fill فرضی با Open کندل و لغزش نامساعد محاسبه می‌شود.
- کمیسیون از تنظیمات موتور و لغزش از PAPER_SLIPPAGE_BPS گرفته می‌شود؛ این‌ها فرضیات شبیه‌سازی‌اند، نه تضمین هزینهٔ اجرای واقعی.
- وضعیت پوزیشن‌ها و حساب Paper در BotState ذخیره می‌شود و در اجرای بعدی ادامه پیدا می‌کند.
- زمان‌بند هر ۵ دقیقه فقط زمان و وضعیت Workflowها را بررسی می‌کند؛ تنها یک اجرای تحلیل/مدیریت برای هر کندل ۴ساعته Dispatch می‌شود. هیچ Monitor پنج‌دقیقه‌ای قیمت یا پوزیشن را Poll نمی‌کند.
- Scheduler زمان UTC را مبنا می‌گیرد و برای هر پنجرهٔ چهارساعته حداکثر یک Bot اجرا می‌کند.

فیلتر سراسری Calm Market در مسیر Paper فعال است و فقط ورودهای جدید را کنترل می‌کند؛ مدیریت و خروج پوزیشن‌های باز مستقل از این فیلتر ادامه دارد. شروط Pine و منطق تولید سیگنال اصلی تغییر نمی‌کنند.

## ۶) نکات مهم دربارهٔ دفتر Paper

- رکوردهای قدیمی حساب Demo به دفتر Paper منتقل یا خودکار پذیرفته نمی‌شوند.
- اگر یک دفتر Paper از قبل وجود داشته باشد، تغییر PAPER_INITIAL_CAPITAL موجودی آن را بازنشانی نمی‌کند. این کار برای جلوگیری از پاک‌شدن ناخواستهٔ تاریخچه است.
- برای شروع دفتر آزمایشی مستقل، از روش Reset کنترل‌شده استفاده کن؛ پاک‌کردن دستی ردیف‌های Positions بدون هماهنگ‌کردن BotState باعث ناسازگاری گزارش‌ها می‌شود.
- Position Monitor workflow فقط برای اجرای دستی و مدیریت رکوردهای Paper است؛ Scheduler آن را در هر ۵ دقیقه اجرا نمی‌کند.
- فایل bitget-demo-check.yml ابزار قدیمی و جداگانهٔ بررسی Read-only است؛ در مسیر فعال Bot یا شبیه‌سازی استفاده نمی‌شود و برای اجرای Paper لازم نیست.

## ۷) تست‌های امنیت و صحت

گزارش‌دهی Bot به Apps Script از شناسهٔ یکتای `request_id` استفاده می‌کند. در صورت Timeout یا پاسخ موقت `report_in_progress`، کلاینت همان شناسه را با Retry کنترل‌شده دوباره می‌فرستد؛ Apps Script درخواست تکمیل‌شده را Deduplicate می‌کند تا رویدادها، ثبت پوزیشن و اعلان تلگرام دوباره اجرا نشوند. گزارش اولیه فقط ذخیره می‌شود و اعلان تلگرام به گزارش نهایی موکول می‌شود. مقادیر BotState در یک عملیات دسته‌ای نوشته می‌شوند و اگر Snapshot نهایی زمان پایان داشته باشد اما `run_end` در رویدادها نباشد، Control Plane آن را پیش از ذخیره اضافه می‌کند.

پس از Deploy نسخهٔ جدید `Code.gs`، یک اجرای Bot باید این شرایط را تأیید کند: `run_status=success`، تعداد رویدادهای ذخیره‌شده برابر تعداد دریافتی، `run_end_events_saved>=1`، `notification_errors=0` و گزارش نهایی موجود در `BotState`. صرفاً سبزشدن تست‌های آفلاین برای تأیید چرخهٔ عملی کافی نیست.

با تغییر هستهٔ Paper یا Workflowها، Build and verify encrypted paper runtime اجرا می‌شود. این Workflow:
1. checksum و قالب payload رمزگذاری‌شده را بررسی می‌کند؛
2. موتور Paper را در فضای موقت به payload تزریق و مسیر اصلی runner.py را به آن متصل می‌کند؛
3. صحت ZIP و رفت‌وبرگشت AES-GCM را بررسی می‌کند؛
4. سه اسکن مستقل ایمنی و ساختار اجرا می‌کند؛
5. کد Python را Compile و تمام تست‌های آفلاین Runtime را اجرا می‌کند؛
6. در صورت موفقیت، فقط payload رمزگذاری‌شده و checksum را Commit می‌کند.

در GitHub Actions باید همهٔ این مراحل سبز باشند. فایل‌های Python رمزگشایی‌شده فقط در Runner موقت وجود دارند و در مخزن یا Artifact عمومی ذخیره نمی‌شوند.


## ۸) حفاظت از سورس و رمزنگاری

### کدهای رمزگذاری‌شده

- فایل `private_bundle/bot_payload.bin` شامل Runtime اجرایی و ماژول استراتژی Python است و با AES-256-GCM رمزنگاری می‌شود.
- دو فایل مربوط به موتور اختصاصی Paper نیز اکنون به‌طور مستقل رمزگذاری شده‌اند:
  - `scripts/secure_source/paper_runner.py.enc`
  - `scripts/secure_source/test_paper_runner.py.enc`
- این دو فایل با AES-256-GCM و برچسب‌های وابسته به نام فایل رمزگذاری شده‌اند. بازسازی Runtime آن‌ها را فقط در دایرکتوری موقت GitHub Actions رمزگشایی، Compile و در Payload رمزگذاری‌شده تزریق می‌کند.
- ابزار رمزگذاری/رمزگشایی `scripts/decrypt_protected_source.py` فقط Secret را از متغیر محیطی `BOT_BUNDLE_PASSPHRASE` می‌خواند. مقدار Secret در سورس، آرگومان خط فرمان یا Artifact قرار نمی‌گیرد.
- نسخه‌های قابل‌خواندن این دو فایل در شاخهٔ فعلی مخزن عمومی حذف شده‌اند. Build باید وجود نداشتن فایل plaintext در Git را نیز بررسی کند.

### بخش‌هایی که باید خوانا بمانند

این فایل‌ها منطق تولید سیگنال یا مدیریت معاملاتی اختصاصی را اجرا نمی‌کنند؛ نقش اجرایی/زیرساختی دارند و پلتفرم مربوطه باید متن آن‌ها را بخواند:

| بخش | کارکرد |
|---|---|
| `.github/workflows/*.yml` | تعریف مراحل GitHub Actions، متغیرهای محیطی، اجرای Bot، تست‌ها و زمان‌بندی/Dispatch |
| `google-apps-script/Code.gs` | دریافت گزارش، احراز هویت درخواست، ذخیره State، Events و Positions در Sheets و فرمان‌ها/اعلان‌های Telegram |
| `google-apps-script/CloudScheduler.gs` | Trigger زمان‌بندی‌شده، بررسی Workflowهای فعال و Dispatch یک تحلیل برای هر کندل ۴ساعته |
| `scripts/paper_control_plane.py` | ارتباط Bot با Apps Script، Retry و جلوگیری از ثبت تکراری گزارش‌ها |
| `scripts/rebuild_paper_runtime.py` و ابزارهای Build | رمزگشایی موقت سورس محافظت‌شده، تزریق آن به Runtime و اعتبارسنجی/رمزگذاری مجدد |

رمزکردن این فایل‌ها به‌شکل ciphertext خام، مانع خواندن و اجرای آن‌ها توسط GitHub Actions یا Google Apps Script می‌شود. در حال حاضر آن‌ها به‌صورت متن قابل‌اجرا باقی می‌مانند؛ اما منطق اصلی استراتژی در این فایل‌ها نگهداری نمی‌شود.

### نسخهٔ منبع استراتژی و محدودیت تاریخچه

- مخزن منبع جداگانهٔ `Gust12034/Breakout-V1-Dynamic` اکنون Private است و نسخهٔ مرجع `strategy.py` و فایل Pine در آن به‌صورت متن قابل‌ویرایش نگهداری می‌شوند. نسخهٔ مورد استفاده در Runtime فعال Cloud Runner در `bot_payload.bin` رمزگذاری شده است.
- فایل Pine برای ویرایش/اجرا در Pine Editor باید به‌صورت کد قابل‌خواندن در اختیار TradingView قرار گیرد؛ ciphertext را نمی‌توان مستقیماً در Pine Editor اجرا یا ویرایش کرد.
- مخزن Deployment عمومی باقی می‌ماند؛ خصوصی‌کردن آن شرط اجرای سیستم نیست.
- رمزگذاری فایل‌ها در Commitهای جدید، محتوای plaintext موجود در Commitهای قدیمی، Cloneها، Forkها یا Cacheهای احتمالی را پاک نمی‌کند. در تاریخچهٔ قبلی مخزن عمومی نسخه‌های متنی موتور Paper و ابزار قدیمی Build وجود داشته‌اند. آن ابزار قدیمی از شاخهٔ فعلی حذف شده، اما حذف آن از Commitهای قدیمی بدون بازنویسی مخرب تاریخچه ممکن نیست.
- تا زمانی که تاریخچه بازنویسی نشده باشد، نباید فرض کرد که کدهای قدیمیِ قبلاً عمومی‌شده، محرمانه شده‌اند.

کلیدها و توکن‌ها را در Git یا GitHub Variables قرار نده؛ فقط در GitHub Secrets و Apps Script Script Properties نگهداری کن. احراز هویت دومرحله‌ای و حداقل دسترسی Collaboratorها را فعال نگه دار و لاگ‌ها را از چاپ سورس، کلیدها و داده‌های حساس دور نگه دار.