# Словари для скачивания

## Опечатки

`libreoffice-en.tsv` и `libreoffice-ru.tsv` содержат адаптированные словари автозамены LibreOffice 26.2.7.3. Copyright © Oracle and/or its affiliates, LibreOffice contributors and/or their affiliates. Таблицы распространяются по MPL 2.0. Уведомления для материала из Apache OpenOffice и тексты лицензий поставляются рядом с таблицами. [Лицензии LibreOffice](https://www.libreoffice.org/licenses/)

- [Исходная английская таблица](https://raw.githubusercontent.com/LibreOffice/core/libreoffice-26.2.7.3/extras/source/autocorr/lang/en-US/DocumentList.xml)
- [Исходная русская таблица](https://raw.githubusercontent.com/LibreOffice/core/libreoffice-26.2.7.3/extras/source/autocorr/lang/ru/DocumentList.xml)

Из XML оставлены однозначные пары строчных слов длиной от 3 до 96 букв в одном алфавите. Символы, фразы и чистые замены «е» на «ё» пропущены. При проверке этой версии по Hunspell были исключены четыре английские пары. Каждая строка TSV содержит опечатку и исправление.

## Карта слов

`kartaslov-l1_5.csv` — исходная таблица «Орфографические ошибки и опечатки» проекта «Карта слов» (`dkulagin`) из коммита `261eb5a10f558da87c5d8c0bfc51c3cd79719799`. Йцукен сохраняет все 85 550 записей и их веса в исходном порядке. Размер загрузки и файла CSV — 3 026 979 байт. При нескольких строках для одной опечатки Йцукен применяет первую замену с учётом приоритета пользовательских правил и словарей LibreOffice. [Исходный CSV](https://github.com/dkulagin/kartaslov/blob/261eb5a10f558da87c5d8c0bfc51c3cd79719799/dataset/orfo_and_typos/orfo_and_typos.L1_5.csv)

Лицензия данных — CC BY-NC-SA 4.0. Атрибуция и ссылка на лицензию сохраняются в соседнем файле `kartaslov-l1_5.LICENSE.txt`. При некоммерческом распространении сохраняйте атрибуцию и условия лицензии. При распространении переработанных данных укажите изменения и применяйте ту же лицензию. Коммерческое использование согласуется отдельно с авторами. [Лицензия](https://creativecommons.org/licenses/by-nc-sa/4.0/) · [Условия авторов](https://github.com/dkulagin/kartaslov/blob/master/readme/commercial_use.md)

## Расстановка «ё»

`eyo-words.txt` содержит словоформы из Eyo Kernel 4.1.1, коммит `5df5a4905d927cc8644ad464582dc889d14ac6cc`. Автор проекта Denis Seleznev указывает php-yoficator как первоначальный источник. Лицензия MIT из релиза поставляется в файле `Eyo-MIT.txt`. [Релиз eyo-kernel 4.1.1](https://registry.npmjs.org/eyo-kernel/4.1.1) · [Исходный словарь](https://github.com/e2yo/eyo-kernel/tree/5df5a4905d927cc8644ad464582dc889d14ac6cc/dictionary)

Из `safe.txt` развёрнуты окончания. Оставлены строчные слова длиной от 2 до 96 букв, у которых вариант с «е» имеет ровно одну форму с «ё». Формы, зависящие от регистра, и совпадения с `not_safe.txt` исключены.

## Технические термины

`cspell-software-terms.txt` содержит термины, названия программ, сетевую лексику, веб-сервисы и аббревиатуры из `@cspell/dict-software-terms` 5.4.11. Лицензия MIT поставляется в файле `CSpell-MIT.txt`. Оставлены отдельные записи длиной от 4 до 96 символов с латинскими буквами, цифрами и дефисами. При наборе Йцукен учитывает начало этих терминов при принятии решения о смене раскладки. [Релиз CSpell 5.4.11](https://registry.npmjs.org/@cspell%2fdict-software-terms/5.4.11)

Файлы скачиваются из указанных релизов. Резервный источник для таблиц LibreOffice предоставляется [FreeDesktop](https://cgit.freedesktop.org/libreoffice/core/). Приложение сверяет размер и SHA-256 исходника. Преобразованные словари хранятся в `$XDG_DATA_HOME/smeni-layout/text-dictionaries` (обычно `~/.local/share/smeni-layout/text-dictionaries`).
