
with open('web/app.js', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# 1. Находим блок, который нужно перенести
target_idx = None
for i, line in enumerate(lines):
    if 'if (bridgeMethod("downloadTrack"))' in line:
        target_idx = i
        break

if target_idx is None:
    print("❌ Не нашел строку с bridgeMethod. Возможно, она уже исправлена.")
else:
    # Блок обычно начинается за 2 строки до этого (комментарии)
    start_idx = target_idx - 2
    # И заканчивается на 3 строки после (setInterval + })
    end_idx = target_idx + 3

    # Проверяем, что мы захватили правильный блок
    block = lines[start_idx:end_idx+1]
    if "Пока приложение открыто" in "".join(block) and "autoSyncNewTracks" in "".join(block):
        # Удаляем блок с текущего (неправильного) места
        del lines[start_idx:end_idx+1]

        # 2. Ищем место для вставки: перед закрывающей '});'
        # которая находится прямо перед комментарием "Android сообщает"
        insert_idx = None
        for i in range(len(lines)-1, -1, -1):
            if "// Android сообщает, что статус скачивания изменился." in lines[i]:
                # Ищем '});' прямо перед этим комментарием
                for j in range(i-1, max(0, i-5), -1):
                    if lines[j].strip() == '});':
                        insert_idx = j
                        break
                break

        if insert_idx is not None:
            # Вставляем блок прямо перед '});'
            lines[insert_idx:insert_idx] = ['\n'] + block + ['\n']

            with open('web/app.js', 'w', encoding='utf-8') as f:
                f.writelines(lines)
            print("✅ Успешно! Блок перемещен внутрь основной функции.")
            print("💡 Ошибка ReferenceError должна исчезнуть. Обнови страницу в браузере (Ctrl+F5).")
        else:
            print("❌ Не удалось найти закрывающую '});' для вставки.")
    else:
        print("❌ Структура блока не совпадает с ожидаемой.")
