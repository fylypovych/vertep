# #615: ізольований smoke production-образу ComfyUI

База роботи: `4b3c3214e372826a6d37d5ec0ee315354342e10b` (0.0.5.62).
[Попередня звірка](https://github.com/fylypovych/vertep/issues/615#issuecomment-7736691328): NVIDIA не зміг пройти GPU CDI, AMD перевищив час збірки; імпорт і реєстрація VHS не перевірені.

## Повтор на ізольованому фізичному стенді

Верифікувати підписаний release bundle штатним процесом; взяти його `images.json` і точний source SHA. Запуск із Linux Docker Unix socket і виділеним GPU, не з production daemon:

```bash
python3 tests/test_comfyui_smoke.py --disposable --variant nvidia \
  --images-json /path/to/verified/images.json --release-sha FULL_GIT_SHA \
  --report-dir reports/comfyui-smoke-RELEASE-nvidia
python3 tests/test_comfyui_smoke.py --disposable --variant amd \
  --images-json /path/to/verified/images.json --release-sha FULL_GIT_SHA \
  --report-dir reports/comfyui-smoke-RELEASE-amd
```

Перевіряється **опублікований production-образ**, а не локальна збірка. OCI digest береться із lock, звіряється з Docker RepoDigests і не підміняється локальним image ID. Source SHA записується як переданий оператором; harness не перевіряє підпис release самостійно. Результат містить hash images.json, команди, OCI digest, окремий local ID, startup logs і live /object_info. Відсутній `VHS_VideoCombine`, неперевірені логи, import failure, неправильна прив'язка endpoint і зупинка контейнера не дають PASS. Вибір одного варіанта лишає інший NOT RUN.

Кожен контейнер має унікальне ім'я; Docker обирає порт localhost, із CLI перевіряється саме прив'язка створеного ID. Без host network, privileged, зовнішніх mount або видалення за іменем; cleanup лише за отриманим ID. За замовчуванням NVIDIA device 0 або AMD renderD128; на окремому дозволеному GPU передати відповідний `--gpu-index`.

## Фактичні результати роботи

- `python3 tests/test_comfyui_smoke.py --help` — PASS.
- `python3 tests/test_comfyui_smoke_harness.py` — 4 fixture tests PASS, без Docker; перевірено обидва варіанти, digest mismatch, чужий endpoint, відсутній VHS, import error і cleanup.
- Фізичні NVIDIA та AMD — **NOT RUN**: Docker і GPU недоступні в хмарному середовищі. Інфраструктурні помилки історичного запуску не спростовані. Стендове D12 приймання залишається в #597.
