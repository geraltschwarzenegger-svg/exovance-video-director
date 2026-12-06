# Монтаж и инструменты Exovance

Репозиторий содержит навык Codex `exovance-production` в [`.agents/skills`](../.agents/skills/exovance-production/SKILL.md). Он подбирает технологию под ролик и пользуется описанными здесь командами. Открой корень репозитория в Codex, чтобы применялись также указания из `AGENTS.md`.

## Что подключено

| Инструмент | Вход в проект |
| --- | --- |
| FFmpeg, FFprobe, Tesseract | Аудит исходника, OCR, таймлайн, сведение, титры, маски и декодирование финала. [Фильтры FFmpeg](https://ffmpeg.org/ffmpeg-filters.html) · [Tesseract CLI](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html) |
| PySceneDetect и OpenCV | Поиск возможных склеек и совмещение PNG-фона по деталям вокруг надписи. Опциональные зависимости в [`requirements-analysis.txt`](../requirements-analysis.txt). [PySceneDetect](https://www.scenedetect.com/docs/latest/api/) · [OpenCV ECC](https://docs.opencv.org/4.x/dc/d6b/group__video__track.html) |
| HyperFrames и GSAP | Сценарий проверки и рендера прозрачного MOV. Пример [Exovance](../examples/motion-exovance/index.html) готов к использованию как отдельная композиция. [HyperFrames CLI](https://github.com/heygen-com/hyperframes/blob/main/docs/packages/cli.mdx) |
| Whisper.cpp | Локальная генерация чернового SRT с выбранной моделью. Таймлайн принимает проверенный SRT из любого редактора. [Whisper.cpp](https://github.com/ggml-org/whisper.cpp) |
| Remotion и внешние редакторы | Подходят для новых анимаций, трекинга и интерактивного редактирования при наличии выбранной среды. Передавай прозрачный ProRes 4444 или проверенный MP4. [Remotion](https://www.remotion.dev/docs/transparent-videos) |

FFmpeg нужен с H.264, AAC и drawtext. Для вшивания SRT требуется сборка с libass, для OCR — Tesseract и установленный язык. HyperFrames 0.10.15 требует Node.js 22.19+ и Chromium. Проект не требует API-ключа для этих сценариев. Команда `npm ci` подготавливает закреплённый GSAP для локального чтения. Композиция загружает его из своей папки.

## Аудит и монтаж

```sh
python -m pip install -r requirements-analysis.txt
python scripts/media_audit.py work/intro.mp4 --out-dir work/intro-audit --scenes --ocr --audio-onsets
python scripts/edit_timeline.py examples/timeline.json --check
python scripts/edit_timeline.py examples/timeline.json --output exports/edit.mp4
```

[Пример JSON](../examples/timeline.json) показывает размер, дробный или целый FPS, источники и порядок склеек. Медиафайлы в нём нужно положить по указанным путям или подставить свои. Пути считаются относительно JSON. В `audit.json` поле `scene_candidates` хранит начало и конец каждого отрезка на шкале исходника. Сверяй кандидатов около вспышек, смены света и переходов.

- У клипа `start` включается, `end` исключается. Если `end` пропущен, берётся измеренная длительность. Список `cuts` в `--check` показывает фактические границы в кадрах конечного видео.
- `framing: "fit"` помещает полный кадр в холст с полями. Для согласованного заполнения холста с обрезкой укажи `"fill"`. Размер должен быть чётным.
- Первый звуковой поток клипа используется по умолчанию. `audio: false` отключает его. Музыка читается с указанного `start`, обрезается по таймлайну и заканчивается тишиной, если источника не хватает. `gain_db` задаёт громкость клипов и музыки. Лимитер ограничивает пики перед кодированием. Проверь баланс речи и музыки на слух.
- Поле `subtitles` принимает путь к проверенному UTF-8 SRT по шкале готового монтажа. Поле `overlay` принимает полноразмерный прозрачный MOV с той же частотой и длительностью. Субтитры рисуются поверх графики.

Рендер сначала создаётся во временной папке. Финальный путь появляется после сверки количества кадров, метаданных и полного декодирования. Для экспорта из внешнего редактора вызови [`verify_export.py`](../scripts/verify_export.py) отдельно. Техническая проверка дополняет просмотр склеек, масок и титров и прослушивание звука.

## Разбор референсов

- В уроке Джеймса Бонанно разметка музыкальной дорожки начинается около 00:45, работа с крупностью и движением — около 01:30. Для эдита подставляй под маркер только тот кадр, который продолжает действие или даёт нужный акцент. [Adobe Learn](https://www.adobe.com/learn/premiere-pro/web/add-music-to-travel-videos)
- Пол Мэклисс описывает, как для «Малыша на драйве» музыку, реплики и ключевые звуки собрали ещё до съёмок. Для музыкального эдита сначала выстрой звуковую фразу, затем проверь по ней движение, паузы и склейки. [Интервью монтажёра](https://www.motionpictures.org/2018/03/baby-drivers-oscar-nominated-editor-paul-machliss-marrying-music-mayhem-2/)
- В упражнении Blackmagic ракурсы музыкального клипа сняты отдельными дублями под одну фонограмму. Совмести дубли по общему звуку и проверь жесты и синхрон на смене ракурса. [The Editor’s Guide to DaVinci Resolve 20, урок 4](https://www.blackmagicdesign.com/products/davinciresolve/training)
- В уроке Иэна Робинсона по восстановлению дороги маску с учётом тени ведут за объектом, затем проверяют чистый кадр при движении камеры. Для знаков сначала проверяй фон в полном кадре и только потом выводи новую подпись. [Adobe After Effects Learn](https://www.adobe.com/learn/after-effects/web/remove-unwanted-element)

## Восстановление исходного фона

Если исходный знак отдельным слоем, отключи его в монтажном проекте. Для запечённого текста подготовь чистую копию или синхронные кадры той же сцены. Команда `align` совмещает **одну пару PNG** и оценивает сдвиг по фону за пределами указанной области. Для перспективы или движущихся предметов собери синхронный видеослой и маску, сверяя их по всей сцене.

```sh
python scripts/replace_text.py align work/marked.png work/clean.png work/aligned.png --roi 80 216 185 40
python scripts/replace_text.py mask work/marked.png work/aligned.png work/mask.png --roi 80 216 185 40
python scripts/replace_text.py remove work/source.mp4 work/review.mkv --clean-plate work/aligned.png --mask work/mask.png --start 0 --end 3 --review 0 3
python scripts/replace_text.py remove work/source.mp4 exports/clean.mp4 --clean-plate work/aligned.png --mask work/mask.png --start 0 --end 3 --reviewed-background work/review.mkv
```

Координаты и интервалы в примере условные. На пробе проверь буквы, тень, ореол и продолжение деталей по краям маски. Оцени область в движении. При заблокированной непрозрачным знаком детализации покажи проблемный таймкод и запроси чистый источник. [Расширенный порядок восстановления](text-replacement.md)

## Прозрачная анимация и SRT

```sh
npm ci --prefix examples/motion-exovance
npx --yes hyperframes@0.10.15 doctor
npx --yes hyperframes@0.10.15 check examples/motion-exovance
npx --yes hyperframes@0.10.15 render examples/motion-exovance --format mov --fps 30 --strict --no-best-effort --output work/exovance-title.mov
```

Пример длится три секунды и имеет размер 720 × 1280. Начало и конец прозрачны, а вертикальный отступ учитывает интерфейс соцсетей. Для своего ролика выставь в композиции размер, полную длительность и тайминг титра. Используй ProRes 4444 с прозрачностью, затем укажи MOV в поле `overlay` или передай в `replace_text.py render --title-overlay` для локальной замены. Проверь первый кадр, проявление, пик читаемости и кадры после ухода. Для прозрачного слоя пустой первый кадр и отсутствие звука ожидаемы. Если Chrome установлен, но HyperFrames пытается загрузить другой, укажи путь через `HYPERFRAMES_BROWSER_PATH`. При зависании потокового захвата попробуй `PRODUCER_ENABLE_STREAMING_ENCODE=false`.

Для локальной расшифровки установи [Whisper.cpp](https://github.com/ggml-org/whisper.cpp#quick-start) и выбери модель. Для русской речи подойдёт многоязычная `small`. Ниже команда запишет `work/captions.srt`. Сверь текст, переносы, имена и синхронизацию на черновом монтаже.

```sh
ffmpeg -i work/dialogue.wav -ac 1 -ar 16000 -c:a pcm_s16le work/dialogue-16k.wav
whisper-cli -m work/ggml-small.bin -f work/dialogue-16k.wav -l ru -osrt -of work/captions
```

Для отдельной реплики, смешанной с музыкой, Whisper даёт таймкод и текст. Саму правку звука делай по доступным дорожкам и проверяй на пробе.
