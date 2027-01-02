# reinstall 自定义分区增强版

基于 [bin456789/reinstall](https://github.com/bin456789/reinstall)，增加 Ubuntu 24.04 x86_64 自定义分区和双盘软件 RAID 功能，保留官方提交历史。

[![Custom partitions](https://github.com/imagehubcc/reinstall/actions/workflows/custom-partitions.yml/badge.svg)](https://github.com/imagehubcc/reinstall/actions/workflows/custom-partitions.yml)

> [!CAUTION]
> 重装会清空目标磁盘的全部数据，包括已有的 `/data` 分区。操作前请备份，并确保可通过控制台或 IPMI 恢复访问。

## 功能

- 自定义根分区、可选独立 `/boot` 和数据分区大小，支持根分区自动使用剩余空间。
- 数据分区支持固定大小或 `rest` 使用剩余空间；`/data` 只是默认挂载点，可改为 `/home`、`/opt` 等自定义路径。支持多个自定义数据分区。
- 自动识别 BIOS/UEFI：UEFI 默认创建 512MiB EFI 分区；BIOS 创建 1MiB BIOS-GRUB 保留分区。
- 清盘前检查参数与容量，自动配置 UUID 挂载和引导。

自定义分区目前仅支持 **Linux → Ubuntu 24.04 x86_64 云镜像安装**。使用 GPT 分区，root/boot/data 为 ext4，EFI 为 FAT32。
不支持新增参数的场景：其他发行版或版本、ARM、Windows 入口、ISO 安装、LVM、硬件阵列调整、加密及保留已有分区。
**不传 RAID 和分区参数时沿用上游默认布局，Ubuntu 24.04 x86_64 云镜像安装仍执行磁盘保护**；其他系统及用法参阅 [上游文档](https://github.com/bin456789/reinstall#readme)。

## 使用

获取完整代码，勿仅下载入口脚本：

```sh
git clone --branch main https://github.com/imagehubcc/reinstall.git
cd reinstall
```

可选的离线布局预览，不会读取或修改磁盘：

```sh
sh partition-plan.sh --disk-size 256GiB --boot-mode bios \
  --root-size 64GiB --boot-size 2GiB --data-size rest
```

准备重装。实际引导模式和磁盘容量自动识别，无需指定 EFI 大小：

```sh
sudo bash reinstall.sh ubuntu 24.04 \
  --username root \
  --password 'YOUR_ROOT_PASSWORD' \
  --ssh-port 2222 \
  --root-size 64GiB \
  --boot-size 2GiB \
  --data-size rest \
  --data-mount /data \
  --hold 2
```

`--username root` 指定 root 账号，`--password` 设置所选账号的密码，请将 `YOUR_ROOT_PASSWORD` 替换为自己的密码。省略这两个参数时按提示设置。

- 建议用英文单引号包裹密码，避免 `$`、`!`、空格等被 shell 解释；引号不属于密码。密码含英文单引号时，建议省略 `--password`，按提示输入，也可避免密码留在 shell 历史中。
- Ubuntu 下可用 `--username alice` 指定普通用户：创建该账号及 `/home/alice`，密码用于该账号登录，并授予免密 sudo 权限，可用 `sudo -i` 切换到 root；不会同时设置 root 密码或主动开启 root 的 SSH 密码登录。

示例中的 `--ssh-port 2222` 将新系统的 SSH 端口设为 2222，请替换为实际需要的端口，并放行防火墙或安全组。省略该参数时默认使用 22。安装后通过 `ssh -p 2222 root@SERVER_IP` 连接。

还可用 `--hostname web01` 设置主机名，`--dns 1.1.1.1,9.9.9.9` 设置安装环境和新系统的 DNS。指定 `--mirror mirror.nju.edu.cn` 后，无论服务器所在地都会使用指定镜像站。云镜像安装不支持中科大镜像。
多磁盘机器应先用 `lsblk` 确认目标，再通过 `--target-disk` 指定。

普通安装准备完成后，执行 `sudo reboot` 开始重装。Linux 下可选 `--kexec`，LiveOS 环境会自动使用 kexec。使用该方式时，按脚本提示执行 `sudo kexec -e` 进入安装环境。LiveOS 下请仔细核对目标磁盘。

`--hold 2` 会在安装结束后暂停，新系统挂载于 `/os`：

```sh
lsblk -b -o NAME,SIZE,FSTYPE,MOUNTPOINTS
cat /os/etc/fstab
```

确认后执行 `reboot` 进入新系统。省略 `--hold 2` 时，安装结束后自动重启。

只设置独立 boot，剩余空间全部给根分区（账号、密码和 SSH 端口参数可按需添加）：

```sh
sudo bash reinstall.sh ubuntu 24.04 --target-disk /dev/nvme0n1 --boot-size 2GiB
```

也可显式添加 `--root-size rest`；不指定数据分区参数就不创建数据分区。

例如，同时划分 `/home`、`/opt`，剩余空间挂载到 `/data`：

```sh
sudo bash reinstall.sh ubuntu 24.04 \
  --root-size 64GiB --boot-size 2GiB \
  --data-size 50GiB /home \
  --data-size 30GiB /opt \
  --data-size rest /data
```

每个 `--data-size 大小 /挂载点` 创建一个独立 ext4 分区，均位于同一目标磁盘。`/data` 只是默认挂载点，`/home`、`/opt` 等允许的路径使用相同机制。
旧用法 `--data-size rest --data-mount /home` 和省略挂载点时默认 `/data` 的行为保留；新旧语法不能混用。
`/etc`、`/usr`、`/var` 等关键系统目录及符号链接路径不支持。重装仍会清空目标磁盘，不保留原有数据。

## 多盘服务器

从 Linux 安装 Ubuntu 24.04 x86_64 云镜像时，请使用完整仓库。先核对型号、序列号、WWN 和容量，再预演。以下设备名仅为示例。

```sh
sudo bash reinstall.sh ubuntu 24.04 --target-disk /dev/sdb --boot-size 2GiB --dry-run
```

- `--dry-run` 只检查选盘和布局，不下载镜像、不改引导、不写分区表。临时安装区按 2 GiB 估算，实际安装会按镜像重算。确认后去掉该参数。
- `--target-disk` 指定一块整盘，可用设备名或 `/dev/disk/by-id/` 链接。省略时自动查找根分区所在的唯一磁盘。多盘时需输入目标盘名（如 `sdb`）确认。无人值守可显式配对 `--target-disk /dev/sdb --confirm-disk sdb`，仅跳过清盘确认。
- 安装环境重新核对磁盘数量、分区表 ID、容量及可读的硬件标识。标识冲突、目标变化、分区设备或检测到 RAID、LVM、ZFS、Btrfs、LUKS 等签名时停止。空盘需有可唯一识别的硬件标识。双盘重建请使用下方专用参数。
- 目标盘会全部重建，`rest` 只使用该盘空间。跨盘安装会使用原系统的引导配置，可能修改 EFI 启动项，不迁移其他磁盘的挂载配置。**BIOS 可能仍启动原系统**，请准备带外控制台并确认固件优先启动新盘。其他安装方式不适用上述保护。

## 双盘软件 RAID

仅支持 Linux 原生 MD 双盘 RAID0 / RAID1。原系统需有 `mdadm`，建议至少 4 GiB 内存。使用完整仓库，先用 `lsblk` 和 `cat /proc/mdstat` 核对磁盘。**两块选中盘的所有分区都会重建，包括原数据分区。脚本不再询问是否清盘。**

例如，将双盘 RAID1 改为 RAID0，根分区 100 GiB，剩余空间挂载到 `/data`。以下命令仅预演，去掉 `--dry-run` 并提供自己的登录凭据后执行，准备成功后重启。

```sh
sudo bash reinstall.sh ubuntu 24.04 \
  --raid 0 --raid-disks /dev/sda,/dev/sdb --rebuild-raid \
  --username root --ssh-key ~/.ssh/id_ed25519.pub \
  --root-size 100GiB --data-size rest /data --dry-run
```

| 目标 | 参数示例 |
|---|---|
| 两块普通盘新建 RAID1 | `--raid 1 --raid-disks /dev/sda,/dev/sdb` |
| RAID0 改 RAID1 | `--raid 1 --raid-disks /dev/sda,/dev/sdb --rebuild-raid` |
| 继承根阵列级别和成员盘，重新分区 | `--raid same --rebuild-raid` |
| 解除阵列，仅在第一块盘装系统，另一块清空 | `--raid none --raid-disks /dev/sda,/dev/sdb --rebuild-raid --target-disk /dev/sda` |

- 提供 `--ssh-key` 或 `--password`，默认用户为 root。无需 `--confirm-disk`。只有 `same` 可以自动选盘，且要求根文件系统直接位于完整双盘 MD 上。
- 已有阵列须指定 `--rebuild-raid`。只支持健康、同步完成的两盘阵列。缺盘、成员跨出所选范围、设备身份变化等情况会直接退出。重建不会迁移原数据或继承原分区大小。
- 根和数据分区按阵列可用容量指定大小。默认根使用 `rest`，也可使用下方自定义分区参数。两盘容量不同时按较小盘计算。RAID0 任一盘损坏都会导致系统不可用。
- 双盘阵列固定使用独立 RAID1 `/boot`（默认 2 GiB，可调大小，不能设为 0）。BIOS 两盘均安装 GRUB，UEFI 每盘独立 ESP。固件能否在缺盘时自动切换启动盘取决于机器配置。
- 镜像暂存内存，Alpine 需要至少 2 GiB 可用内存。此模式不支持硬件 RAID 级别切换、LVM、嵌套阵列或在线转换。

## 分区参数

| 参数 | 说明 |
| --- | --- |
| `--root-size SIZE` 或 `--root-size rest` | 可选，固定大小至少 8GiB；省略时自动分配，规则见下 |
| `--boot-size SIZE` | 可选独立 `/boot`，至少 512MiB；省略或设为 `0` 则不单独分区 |
| `--data-size SIZE /PATH` 或 `--data-size rest /PATH` | 可重复指定多个数据分区，固定大小至少 1GiB；最多一个使用 `rest` |
| `--data-size SIZE` 或 `--data-size rest` | 保留旧的单数据分区用法；`0` 表示不创建 |
| `--data-mount /PATH` | 数据分区挂载点，默认 `/data` |
| `--efi-size SIZE` | 可选 UEFI 大小覆盖，默认 512MiB，至少 100MiB；通常无需指定 |

SIZE 支持正整数 `MiB/GiB/TiB`、十进制 `MB/GB/TB`，以及二进制别名 `M/G/T`。十进制大小向上取整到 MiB。
参数可按需省略，默认规则如下：

- 只指定 boot、EFI 或 `--root-size rest`：根分区使用其余空间，不创建 data。
- 所有数据分区均为固定大小，省略 root 大小或指定 `--root-size rest`：根分区使用扣除这些分区后的其余空间。
- 指定 `--data-size rest` 时，必须用 `--root-size SIZE` 明确根分区大小；省略会提示补充参数，不会擅自分配。
- 指定 `--data-mount /PATH`、省略 data 大小：按 data 使用 `rest` 处理，同样要求明确根分区大小。
- `--root-size rest` 不指定数据分区合法。root 与数据分区合计最多一个显式 `rest`；数据 `rest` 不受参数顺序影响，实际放在固定数据分区之后。
- 重复或互为父子的挂载点、多处 `rest`、新旧数据语法混用，以及 `--data-size 0` 同时指定挂载点会报错。缺少必要值、容量不足和非法值也会拒绝，不会静默忽略。

root 和所有数据分区均为固定大小时，多余空间保持未分配；`df` 显示的文件系统容量会小于分区大小。
BIOS 下显式传入 `--efi-size` 会在准备阶段报错退出，不会继续清盘；该参数不会改变固件模式。

## 上游更新

维护者在候选分支手动合并官方更新，完成回归检查及 BIOS/UEFI 重装和启动测试后，再更新 `main`。

## 验证与维护

已完成 BIOS VPS、BIOS 独立服务器和嵌套 KVM/OVMF UEFI 的重装、内核维护及启动验证，UEFI 另通过持久 NVRAM 冷启动验证。

- [分区规则与上游更新流程](CUSTOM-PARTITIONS.md)
- [验证范围](VPS-VALIDATION.md)
- [GitHub Actions](https://github.com/imagehubcc/reinstall/actions/workflows/custom-partitions.yml)

主要改动位于 `reinstall.sh`、`trans.sh` 和独立的 `partition-layout.sh`。保留上游 GPL-3.0 许可及作者信息。
