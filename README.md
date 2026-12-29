# ДЗ12. Развёртывание веб-портала в Kubernetes

Цель задания — развернуть Kubernetes на виртуальных машинах, перенести
в него веб-портал и настроить резервное копирование конфигурации кластера.
Стенд в Yandex Cloud использует тему WordPress и 11 учебных материалов из ДЗ11.
На главной странице также добавлена плитка с материалом о текущем задании.

## Устройство стенда

Terraform создаёт две ВМ с Ubuntu 24.04. У каждой ВМ 2 vCPU, 4 ГиБ
оперативной памяти и диск `network-hdd` на 20 ГиБ. kubeadm разворачивает
кластер, containerd запускает контейнеры, Flannel обеспечивает связь подов
между узлами.

| Узел | Компоненты | Доступ |
| --- | --- | --- |
| `dz12-edge` | Управляющий узел Kubernetes, etcd и NGINX Ingress Controller | SSH, HTTP и HTTPS с подтверждённых публичных IPv4 `/32` |
| `dz12-web` | WordPress и MariaDB | Приватный адрес. SSH через входную ВМ, доступ в интернет через NAT |

```mermaid
flowchart TB
    TF[Terraform] -->|создаёт ВМ и сеть| YC
    O[Оператор] -->|HTTP 80| N
    O -->|HTTPS 443| N
    O -->|SSH 22| K

    subgraph YC["Две ВМ в Yandex Cloud"]
        subgraph EDGE["dz12-edge · управляющий узел"]
            K["Управляющая часть Kubernetes"]
            E["etcd · состояние Kubernetes"]
            N["Под NGINX Ingress Controller"]
            K -->|хранит состояние| E
        end

        subgraph WEB["dz12-web · рабочий узел"]
            W["Под WordPress"]
            D["Под MariaDB"]
        end

        K -.-> N
        K -.-> W
        K -.-> D
        N -->|Service wordpress| W
        W -->|Service mariadb| D
    end

    E -->|снимок etcd| B["Резервная копия конфигурации"]
```

Kubernetes размещает поды на ВМ и поддерживает число экземпляров,
заданное в Deployment. Если под WordPress удалить, Kubernetes создаст
новый. Его IP может измениться, а контроллер nginx продолжит направлять запросы
через тот же Service. Статьи остаются в MariaDB на постоянном томе.

Один NGINX Ingress Controller обслуживает оба порта. Для HTTPS достаточно
стандартного `Ingress` класса `dz12-nginx`, который задаёт маршрут к
`Service wordpress`. Для просмотра по HTTP нужны дополнительные правила.
Контроллер разрешает только `GET` и `HEAD` к страницам и статическим файлам,
убирает заголовки авторизации и cookie и перенаправляет вход и админку
на HTTPS. Стандартный `Ingress` не выражает эти правила, поэтому они
заданы в `ConfigMap` того же контроллера.

Манифесты описывают пространство имён, Deployment, Service, Ingress и
локальные постоянные тома с заявками на них (PV и PVC). ConfigMap хранит
параметры и файлы портала. При развёртывании сценарий создаёт Secret с
реквизитами WordPress и MariaDB и отдельный Secret с сертификатом и ключом
TLS. Импорт добавляет отсутствующие статьи по их постоянным адресам.
См. [манифесты Kubernetes](kubernetes) и [файл экспорта WordPress](portal/materials.xml).

## Подготовка

На Windows x64 нужны PowerShell 7, Git, Python 3.12–3.14 и OpenSSH Client.
Для запуска нужен каталог Yandex Cloud с активным платёжным аккаунтом.
Оператору нужны права на создание и удаление ресурсов Compute Cloud, VPC
и Cloud Functions, вызов приватной функции и чтение квот.

```powershell
git clone https://github.com/airiga1897/OTUS_DZ12.git
cd OTUS_DZ12
git branch --all
```

Если файлы стенда опубликованы в другой ветке, выберите её до подготовки окружения.

```powershell
git switch 'ИМЯ_ВЕТКИ'
```

Из корня клона в одной сессии PowerShell выполните подготовку и локальную
проверку. Подготовка устанавливает Terraform, его провайдеры и YC CLI,
при необходимости устанавливает Poetry и создаёт окружение `.venv`.
Для загрузки инструментов и провайдеров нужен доступ в интернет.

```powershell
./scripts/setup.ps1
```

```powershell
poetry run python scripts/check.py
```

### Вход через профиль YC CLI

Создайте профиль YC CLI для этого клона. При входе выберите облако и каталог
стенда. Профиль хранится локально в `.local/yc/config.yaml` и исключён из Git.

```powershell
$env:YC_TRACE_LOG_PATH = 'NUL'
./.tools/bin/yc.exe --config .local/yc/config.yaml init
```

## Развёртывание и доступ

Сценарий сообщает о начале и результате операций с местным временем в формате
`ЧЧ:ММ:СС`. Пока операция выполняется,
примерно раз в 30 секунд обновляется сообщение об ожидании. При настройке ВМ
выводятся текущие этапы установки пакетов, запуска компонентов и импорта данных.

```powershell
poetry run python scripts/lab.py deploy --yc-profile
```

Перед созданием ВМ Terraform создаёт приватную Cloud Function. Вызов с IAM-авторизацией подтверждает IPv4 для HTTPS-маршрута до YC. Сценарий добавляет подтверждённый адрес в список доступа к SSH, HTTP и HTTPS и сохраняет прежние адреса этого облака и каталога. Дополнительные подтверждённые выходы оператора можно задать по одному публичному `/32` на строку в `.local/admin-cidrs.txt`. Доступность SSH проверяется отдельно.

После развёртывания кластер остаётся запущенным. Команда `open` выводит
HTTP-адрес портала и HTTPS-адрес входа в WordPress.

```powershell
poetry run python scripts/lab.py open
```

```powershell
curl.exe --noproxy '*' 'http://ПУБЛИЧНЫЙ_IP/'
```

Подставьте адрес из вывода `open`. Главная страница и 12 статей доступны
по HTTP без установки сертификата. nginx пропускает только `GET` и `HEAD`
к этим страницам и статическим файлам. Прокси убирает `Cookie` и
`Authorization` из запросов по HTTP и `Set-Cookie` из ответов.

Ссылки входа и админки `/wp-login.php` и `/wp-admin/` перенаправляются
с HTTP на HTTPS. Перед входом доверьте в браузере самоподписанный сертификат
этого стенда, сверив его отпечаток SHA-256 из вывода `open`. Для проверки
через curl сертификат можно передать явно.

```powershell
curl.exe --noproxy '*' --cacert .local/portal.crt 'https://ПУБЛИЧНЫЙ_IP/wp-login.php'
```

Для ручной проверки Kubernetes подключитесь к управляющему узлу.
Завершить сеанс можно командой `exit`.

```powershell
poetry run python scripts/lab.py ssh
```

В сеансе SSH выполните:

```bash
kubectl get nodes -o wide
kubectl -n portal get pods,pvc,ingress -o wide
```

## Проверка работающего стенда

```powershell
poetry run python scripts/lab.py verify --yc-profile
```

`verify` проверяет готовность узлов и Deployment, главную страницу и все
12 статей по HTTP. Команда проверяет отклонение HTTP POST, перенаправление
входа и админки на HTTPS и доступность формы входа с проверкой сертификата.
Затем она проверяет таймер, создаёт свежий снимок etcd и проверяет архив.

### Резервное копирование

На управляющем узле таймер `dz12-backup.timer` ежедневно запускает
`dz12-backup.service`. Первый снимок создаётся при `deploy`, а `verify`
запускает службу повторно для получения свежей копии.

1. Сценарий создаёт снимок работающего etcd через `etcdctl snapshot save`
   и сохраняет отчёт `etcdutl snapshot status` с ревизией снимка.
2. Сценарий экспортирует ресурсы портала и определения томов через
   `kubectl`. В архив также входят статические манифесты kubeadm,
   сертификаты, закрытые ключи и конфигурация доступа к Kubernetes.
3. Готовый архив заменяет предыдущий в `/var/lib/dz12/backup/latest.tar.gz`.
   Команды `deploy` и `verify` скачивают его по SSH, проверяют состав
   и ревизию снимка и сохраняют в `.local/cluster-backup.tar.gz`.

Таймер обновляет копию на ВМ. На компьютер оператора архив попадает при
выполнении `deploy` или `verify` из корня клона. Снимок содержит данные
Secret, поэтому каталог `.local/` исключён из Git. Локальный архив
сохраняется после удаления стенда. См. [сценарий резервного копирования](scripts/backup.sh).

Стенд рассчитан на один управляющий и один рабочий узел. Kubernetes использует локальные тома. Резервная копия конфигурации кластера не включает содержимое томов WordPress и MariaDB.

## Удаление

Следующая команда удаляет ВМ, данные их локальных томов, сеть, шлюз и служебную функцию. При подтверждённом удалении по Terraform state и API остаются профиль YC, подтверждённые адреса и последняя локальная резервная копия.

```powershell
poetry run python scripts/lab.py destroy --yc-profile
```

Для временного прогона из клона без действующего или незавершённого
стенда используйте `test-cycle`. При успехе и при ошибке сценарий запускает
удаление созданных ресурсов. При сбое удаления сохраняются данные для
повторного запуска `destroy`.

```powershell
poetry run python scripts/lab.py test-cycle --yc-profile
```

## Подтверждённые результаты

Облачный прогон с единым NGINX Ingress Controller выполнен в
`ru-central1-d` на Kubernetes v1.35.12.

| Проверка | Результат |
| --- | --- |
| Kubernetes | Оба узла достигли состояния `Ready`. Поды NGINX Ingress Controller, WordPress и MariaDB готовы. Оба PVC в состоянии `Bound`. |
| Ingress | Контроллер класса `dz12-nginx` применил маршрут `portal` к WordPress. Kubernetes зарегистрировал событие `AddedOrUpdated`. |
| Портал | Главная страница и все 12 статей открылись по HTTP без сертификата. HTTP POST отклоняется. |
| Вход и админка | `/wp-login.php` и `/wp-admin/` вернули перенаправление `301` на HTTPS. Форма входа открылась с проверкой сертификата. |
| Резервная копия | Таймер активен. `etcdutl` прочитал свежий снимок с ревизией 1020. Архив с манифестами сохранён на компьютере оператора. |
| Восстановление | В отдельном прогоне на новом стенде объекты из снимка проверены через API Kubernetes. После импорта материалов снова открылись все 12 статей. |
| Удаление | Удаление ресурсов подтверждено по состоянию Terraform и API Yandex Cloud. |

Локально пройдены 13 тестов Python и два теста Terraform с имитацией API.
Проверены конфигурация Terraform, синтаксис Bash и YAML, а также фильтрация
заголовков в nginx.

## Файлы

| Каталог | Содержимое |
| --- | --- |
| [terraform](terraform) и [functions](functions) | Инфраструктура YC и приватная функция определения IPv4 |
| [kubernetes](kubernetes) | Манифесты портала, хранилища и Ingress |
| [portal](portal) | Тема WordPress, учебные материалы и импорт |
| [scripts](scripts) | Подготовка, управление стендом, kubeadm и резервное копирование |

Документация по компонентам — [kubeadm](https://v1-35.docs.kubernetes.io/docs/setup/production-environment/tools/kubeadm/install-kubeadm/), [Flannel](https://github.com/flannel-io/flannel/releases/tag/v0.27.4), [NGINX Ingress Controller](https://docs.f5.com/nginx-ingress-controller/), [резервное копирование etcd](https://kubernetes.io/docs/tasks/administer-cluster/configure-upgrade-etcd/).
