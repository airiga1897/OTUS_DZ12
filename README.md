# ДЗ12. Развёртывание веб-портала в Kubernetes

Цель задания — развернуть Kubernetes на виртуальных машинах, перенести
в него веб-портал и настроить резервное копирование конфигурации кластера.
Стенд в Yandex Cloud использует тему WordPress и 11 учебных материалов из ДЗ11.

## Устройство стенда

Terraform создаёт две ВМ с Ubuntu 24.04. У каждой ВМ 2 vCPU, 4 ГиБ
оперативной памяти и диск `network-hdd` на 20 ГиБ. kubeadm разворачивает
кластер, containerd запускает контейнеры, Flannel обеспечивает связь подов
между узлами.

| Узел | Компоненты | Доступ |
| --- | --- | --- |
| `dz12-edge` | Управляющий узел Kubernetes, etcd, Traefik | SSH и HTTPS с подтверждённых публичных IPv4 `/32` |
| `dz12-web` | WordPress и MariaDB | Приватный адрес. SSH через входную ВМ, доступ в интернет через NAT |

```mermaid
flowchart LR
    O[Оператор] -->|HTTPS 443| T[Traefik на dz12-edge]
    O -->|SSH 22| C[Управляющий узел и etcd на dz12-edge]
    T -->|Ingress и Service| W[WordPress на dz12-web]
    W -->|Service| D[MariaDB на dz12-web]
    C -->|systemd timer| B[Архив конфигурации и снимок etcd]
```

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

```powershell
poetry run python scripts/lab.py deploy --yc-profile
```

Перед созданием ВМ Terraform создаёт приватную Cloud Function. Вызов с IAM-авторизацией подтверждает IPv4 для HTTPS-маршрута до YC. Сценарий добавляет подтверждённый адрес в список доступа к SSH и HTTPS и сохраняет прежние адреса этого облака и каталога. Дополнительные подтверждённые выходы оператора можно задать по одному публичному `/32` на строку в `.local/admin-cidrs.txt`. Доступность SSH проверяется отдельно.

После развёртывания кластер остаётся запущенным. Команда `open` выводит
HTTPS-адрес входной ВМ, путь к самоподписанному сертификату и его отпечаток
SHA-256. Для просмотра в браузере добавьте сертификат стенда в доверенные,
сверив отпечаток. Для проверки через curl укажите сертификат явно и вместо
`ПУБЛИЧНЫЙ_IP` подставьте адрес из вывода `open`.

```powershell
poetry run python scripts/lab.py open
```

```powershell
curl.exe --noproxy '*' --cacert .local/portal.crt 'https://ПУБЛИЧНЫЙ_IP/'
```

Для просмотра материалов достаточно открыть главную страницу. Для ручной проверки Kubernetes подключитесь к управляющему узлу. Завершить сеанс можно командой `exit`.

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

`verify` проверяет состояние узлов и Deployment, открывает главную
страницу, каждую из 11 статей и форму входа по HTTPS с проверкой сертификата.
Затем команда проверяет таймер, создаёт свежий снимок etcd и проверяет архив.

### Резервное копирование

Таймер `dz12-backup.timer` ежедневно обновляет архив на управляющем узле.
Команды `deploy` и `verify` копируют проверенный архив в
`.local/cluster-backup.tar.gz`. Архив содержит экспорт ресурсов Kubernetes,
статические манифесты kubeadm, снимок etcd, сертификаты и закрытые ключи.
Снимок содержит данные Secret. Архив хранится локально и исключён из Git.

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

Облачный прогон выполнен в `ru-central1-d` на Kubernetes v1.35.12.

| Проверка | Результат |
| --- | --- |
| Kubernetes | Оба узла достигли состояния `Ready`. Поды Traefik, WordPress и MariaDB готовы. Оба PVC в состоянии `Bound`. |
| Портал | Главная страница, все 11 статей и форма входа открылись по HTTPS с проверкой сертификата. |
| Резервная копия | Таймер активен. `etcdutl` прочитал свежий снимок с ревизией 889. Архив с манифестами сохранён на компьютере оператора. |
| Удаление | Удаление ресурсов подтверждено по состоянию Terraform и API Yandex Cloud. |

Локально пройдены семь тестов Python и два теста Terraform с имитацией API.
Проверены конфигурация Terraform и синтаксис Bash и YAML.

## Файлы

| Каталог | Содержимое |
| --- | --- |
| [terraform](terraform) и [functions](functions) | Инфраструктура YC и приватная функция определения IPv4 |
| [kubernetes](kubernetes) | Манифесты портала, хранилища и Ingress |
| [portal](portal) | Тема WordPress, учебные материалы и импорт |
| [scripts](scripts) | Подготовка, управление стендом, kubeadm и резервное копирование |

Документация по компонентам — [kubeadm](https://v1-35.docs.kubernetes.io/docs/setup/production-environment/tools/kubeadm/install-kubeadm/), [Flannel](https://github.com/flannel-io/flannel/releases/tag/v0.27.4), [Traefik Ingress](https://doc.traefik.io/traefik/v3.6/reference/install-configuration/providers/kubernetes/kubernetes-ingress/), [резервное копирование etcd](https://kubernetes.io/docs/tasks/administer-cluster/configure-upgrade-etcd/).
