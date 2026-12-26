# ДЗ12. Развёртывание веб-портала в Kubernetes

Kubernetes на двух ВМ Ubuntu 24.04 в Yandex Cloud обслуживает WordPress с темой и 11 учебными материалами из предыдущего задания. Terraform создаёт инфраструктуру. kubeadm собирает кластер, containerd запускает контейнеры, Flannel связывает поды на разных ВМ.

| Узел | Роль |
| --- | --- |
| `dz12-edge` | Управляющий узел Kubernetes, etcd, Traefik, вход по SSH и HTTPS |
| `dz12-web` | Приватный рабочий узел с WordPress и MariaDB. Для исходящих запросов используется шлюз NAT |

```mermaid
flowchart LR
    O[Оператор] -->|HTTPS 443| T[Traefik на dz12-edge]
    O -->|SSH 22| C[kubeadm, API и etcd на dz12-edge]
    T -->|Ingress → Service| W[WordPress на dz12-web]
    W -->|Service| D[MariaDB на dz12-web]
    C -->|systemd timer| B[Архив конфигурации и снимок etcd]
```

[Манифесты](kubernetes) задают пространство имён, Deployment, Service, Ingress и локальные PV/PVC. ConfigMap хранит параметры и файлы учебного портала. Реквизиты WordPress и MariaDB и сертификат Traefik создаются при запуске и хранятся в Secret. Импорт [WXR](portal/materials.xml) добавляет отсутствующие статьи по стабильным адресам.

## Подготовка

В Windows PowerShell нужны Git, Python 3.12–3.14 и OpenSSH Client. Подготовка устанавливает Poetry, Terraform и YC CLI внутри клона. Для запуска также нужен каталог Yandex Cloud с активным платёжным аккаунтом. Оператору нужны права на создание и удаление ресурсов Compute Cloud, VPC и Cloud Functions, вызов приватной функции и чтение квот.

```powershell
git clone https://github.com/airiga1897/OTUS_DZ12.git
cd OTUS_DZ12
git branch --all
```

Если файлы стенда опубликованы в другой ветке, выберите её до подготовки окружения.

```powershell
git switch 'ИМЯ_ВЕТКИ'
```

Из корня клона в одной сессии PowerShell выполните подготовку и локальную проверку.

```powershell
./scripts/setup.ps1
```

```powershell
poetry run python scripts/check.py
```

Создайте профиль YC CLI для этого клона. При входе выберите облако и каталог стенда.

```powershell
./.tools/bin/yc.exe --config .local/yc/config.yaml init
```

## Развёртывание и доступ

```powershell
poetry run python scripts/lab.py deploy --yc-profile
```

Перед созданием ВМ Terraform создаёт приватную Cloud Function. Вызов с IAM-авторизацией подтверждает IPv4 для HTTPS-маршрута до YC. Сценарий добавляет подтверждённый адрес в список доступа к SSH и HTTPS и сохраняет прежние адреса этого облака и каталога. Дополнительные подтверждённые выходы оператора можно задать по одному публичному `/32` на строку в `.local/admin-cidrs.txt`. Доступность SSH проверяется отдельно.

После развёртывания кластер остаётся запущенным. Команда `open` выводит прямой HTTPS-адрес входной ВМ, путь к сертификату с IP в SAN и его SHA-256. Для браузера доверьте сертификат этого стенда, сверив отпечаток. Для проверки командой curl передайте сертификат явно.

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

## Проверки и резервное копирование

```powershell
poetry run python scripts/lab.py verify --yc-profile
```

| Проверка | Подтверждённый результат в Yandex Cloud |
| --- | --- |
| Kubernetes | Оба узла `Ready`. Поды Traefik, WordPress и MariaDB готовы. Оба PVC в состоянии `Bound`. |
| Портал | Главная страница, все 11 статей и форма входа открылись по HTTPS с проверкой сертификата. |
| Резервная копия | Таймер активен. `etcdutl` прочитал свежий снимок с ревизией 889. Архив с манифестами скопирован на компьютер оператора. |

Таймер `dz12-backup.timer` ежедневно обновляет архив на управляющем узле. Сценарии `deploy` и `verify` копируют последний проверенный архив в `.local/cluster-backup.tar.gz`. Архив содержит экспорт ресурсов Kubernetes, статические манифесты kubeadm, PKI и снимок etcd. В архив входят закрытые ключи и данные Secret. Храните его как реквизиты доступа.

Стенд рассчитан на один управляющий и один рабочий узел. Kubernetes использует локальные тома. Резервная копия конфигурации кластера не включает содержимое томов WordPress и MariaDB.

**Статус проверки.** Локально пройдены семь тестов Python и два теста Terraform с имитацией API. Проверены конфигурация Terraform и синтаксис Bash и YAML. Облачный прогон выполнен в `ru-central1-d` на Kubernetes v1.35.12. После проверки удаление подтверждено по Terraform state и API Yandex Cloud.

## Удаление

Следующая команда удаляет ВМ, данные их локальных томов, сеть, шлюз и служебную функцию. При подтверждённом удалении по Terraform state и API остаются профиль YC, подтверждённые адреса и последняя локальная резервная копия.

```powershell
poetry run python scripts/lab.py destroy --yc-profile
```

Для отдельного временного прогона из клона без действующего стенда можно запустить весь цикл. По завершении он удаляет ресурсы, включая случай ошибки проверки.

```powershell
poetry run python scripts/lab.py test-cycle --yc-profile
```

## Файлы

| Каталог | Содержимое |
| --- | --- |
| [terraform](terraform) и [functions](functions) | Инфраструктура YC и приватная функция определения IPv4 |
| [kubernetes](kubernetes) | Манифесты портала, хранилища и Ingress |
| [portal](portal) | Тема WordPress, учебные материалы и импорт |
| [scripts](scripts) | Подготовка, управление стендом, kubeadm и резервное копирование |

Документация по компонентам — [kubeadm](https://v1-35.docs.kubernetes.io/docs/setup/production-environment/tools/kubeadm/install-kubeadm/), [Flannel](https://github.com/flannel-io/flannel/releases/tag/v0.27.4), [Traefik Ingress](https://doc.traefik.io/traefik/v3.6/reference/install-configuration/providers/kubernetes/kubernetes-ingress/), [резервное копирование etcd](https://kubernetes.io/docs/tasks/administer-cluster/configure-upgrade-etcd/).
