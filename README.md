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
flowchart TB
    TF[Terraform] -->|создаёт ВМ и сеть| YC
    O[Оператор] -->|HTTPS 443| T
    O -->|SSH 22| K

    subgraph YC["Две ВМ в Yandex Cloud"]
        subgraph EDGE["dz12-edge · управляющий узел"]
            K["Управляющая часть Kubernetes"]
            E["etcd · состояние Kubernetes"]
            T["Под Traefik"]
            K -->|хранит состояние| E
        end

        subgraph WEB["dz12-web · рабочий узел"]
            W["Под WordPress"]
            D["Под MariaDB"]
        end

        K -.->|управляет подом| T
        K -.-> W
        K -.-> D
        T -->|Ingress и Service wordpress| W
        W -->|Service mariadb| D
    end

    E -->|снимок etcd| B["Резервная копия конфигурации"]
```

Kubernetes размещает поды на ВМ и поддерживает число экземпляров,
заданное в Deployment. Если под WordPress удалить, Kubernetes создаст
новый. Его IP может измениться, а Traefik продолжит направлять запросы
через тот же Service. Статьи остаются в MariaDB на постоянном томе.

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

### Восстановление конфигурации после удаления стенда

Для восстановления на новом стенде из корня клона выполните:

```powershell
poetry run python scripts/lab.py deploy --yc-profile --restore-backup .local/cluster-backup.tar.gz
```

Команда принимает архив конфигурации ДЗ12 и требует отсутствия действующего
или незавершённого стенда. Она восстанавливает etcd, проверяет ресурсы
через API Kubernetes и продолжает настройку портала на новом адресе.
Новые резервные копии сохраняются в отдельный файл
`.local/cluster-backup-restored-*.tar.gz`.

Для ручного восстановления на новых ВМ используйте те же имена
узлов, приватные адреса и сетевые диапазоны. Для управляющей ВМ в этой
схеме это `dz12-edge` и `10.82.2.10`.

1. Передайте архив на новую управляющую ВМ по SSH и распакуйте его в
   каталог, доступный только администратору. Подготовьте containerd, kubeadm,
   `crictl` из пакета `cri-tools` и `etcdutl` версии etcd из сохранённого
   `kubernetes/manifests/etcd.yaml`.
2. На новой управляющей ВМ восстановите `kubernetes/pki` в
   `/etc/kubernetes/pki` и выполните `kubeadm init` с прежними параметрами
   узла, версии Kubernetes и сети подов. Сохранённые сертификаты должны оставаться
   действительными. До запуска портала и подключения рабочего узла
   временно перенесите статические манифесты из
   `/etc/kubernetes/manifests` в отдельный каталог. Через `crictl ps`
   дождитесь остановки API-сервера, etcd и других компонентов управляющего узла.
3. Из каталога с распакованным архивом восстановите снимок в новый каталог
   данных. Укажите прежнее имя участника etcd и его приватный адрес.

   ```bash
   sudo etcdutl snapshot restore etcd.db \
     --name dz12-edge \
     --initial-advertise-peer-urls https://10.82.2.10:2380 \
     --initial-cluster dz12-edge=https://10.82.2.10:2380 \
     --initial-cluster-token dz12-restore \
     --bump-revision 1000000000 --mark-compacted \
     --data-dir /var/lib/etcd-restored
   ```

4. В манифесте `etcd.yaml` у тома `etcd-data` замените
   `hostPath.path` на `/var/lib/etcd-restored` и верните статические
   манифесты в `/etc/kubernetes/manifests`. Когда API станет доступен,
   удалите запись прежней рабочей ВМ командой
   `kubectl delete node dz12-web --ignore-not-found`. Подготовьте каталоги
   локальных томов на новой рабочей ВМ и подключите её через
   `kubeadm join` со свежим токеном. Проверьте `kubectl get nodes` и
   `kubectl -n portal get deployment,pods,pvc,ingress`.

При смене публичного IPv4 обновите HTTPS-адрес портала и сертификат с
новым IP. После удаления стенда тома на новых ВМ пусты. Для восстановления
прежнего содержимого MariaDB и WordPress нужна отдельная копия этих данных.
Восстановление конфигурации испытано на новой управляющей ВМ в Yandex Cloud.
До восстановления пространство имён `portal` отсутствовало. Из снимка
ревизии 889 восстановились Deployment, Service, Ingress, ConfigMap,
Secret и определения томов. Эти ресурсы проверены через API Kubernetes.
При прогоне `deploy --restore-backup` оба узла достигли состояния `Ready`,
все 11 учебных материалов после импорта открылись по HTTPS, а `verify`
создал и проверил новый снимок etcd.
См. [восстановление etcd в Kubernetes](https://v1-35.docs.kubernetes.io/docs/tasks/administer-cluster/configure-upgrade-etcd/)
и [восстановление снимка с повышением ревизии](https://etcd.io/docs/v3.6/op-guide/recovery/#restoring-with-revision-bump).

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
