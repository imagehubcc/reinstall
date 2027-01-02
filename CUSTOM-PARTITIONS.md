# 分区规则与维护

基本用法见 [README](README.md)，验证范围见 [VPS-VALIDATION.md](VPS-VALIDATION.md)。

## 分区规则

- 根分区支持固定大小或 `rest`；省略时按 README 的规则自动分配。`/boot` 和数据分区可选。
- 自动判断 BIOS/UEFI。UEFI 默认 EFI 大小为 512MiB；BIOS 不创建 EFI 分区。
- `--efi-size` 只覆盖 UEFI 默认值，BIOS 下指定时会提前报错。
- `--data-size SIZE /PATH` 可重复指定多个数据分区；旧单数据分区语法保留，新旧语法不能混用。
- root 和所有数据分区合计最多一个显式 `rest`；root 的 `rest` 可以不搭配任何数据分区。数据使用 `rest` 时必须明确 root 固定大小。
- 数据 `rest` 在所有固定数据分区之后创建，与参数顺序无关；仅当 root/所有数据分区都是固定大小时，多余空间保持未分配。
- 重复或互为父子的挂载点会被拒绝；所有数据分区均在同一目标磁盘上创建。
- 数据挂载点支持 `/data`、`/srv/storage`、`/home` 等普通绝对路径。
  拒绝空格、点路径、符号链接及 `/boot`、`/etc`、`/usr`、`/var` 等关键系统目录。
- 分区大小按 MiB 对齐，预留引导及 GPT 元数据空间。文件系统元数据与保留块会影响可用容量。

安装时先建立引导分区、可选 boot、root 和临时 installer。系统复制完成后删除 installer，
按需扩容 root 的分区和 ext4 文件系统，再逐个创建数据分区，因此 root 或数据分区的 `rest` 均可回收临时安装空间，无需缩小根分区。
root/boot 使用目标系统的格式化工具；fstab 使用实际 UUID，EFI 跳转按 boot 文件系统生成。

`--hold 2` 可暂停在安装完成后的 Alpine 环境。自定义模式禁用 `/trans.sh update`，
避免混入其他版本的安装逻辑；需要更新时应重新获取完整仓库。

## 手动合并上游

`origin` 对应本 fork，`upstream` 对应官方仓库。首次添加官方远端：

```sh
git remote add upstream https://github.com/bin456789/reinstall.git
```

在干净工作区创建集成分支：

```sh
git fetch upstream
git switch -c integrate/upstream-YYYYMMDD
python3 tools/check-upstream.py upstream/main
git merge upstream/main
```

适配冲突后，将本次官方完整提交号写入 `UPSTREAM_COMMIT` 并提交。运行离线检查及下文的 Hyper-V 安装回归，确认报告通过且指向同一候选提交，再将该提交快进合入 `main`。
不能只更新版本记录而不合并源码。重点检查分区、文件复制、GRUB、启动参数及 initrd 打包逻辑；
无 Git 冲突不代表安装兼容，不在重装期间动态合并上游。

## 本机 Hyper-V 安装回归

需要 Windows Hyper-V、可出网的 `Default Switch`、Python 3 和 Git。在管理员 PowerShell 中，从仓库根目录运行：

```powershell
python -m pip install paramiko pycdlib
python tests/install_hyperv.py --ref HEAD
```

跨盘回归使用 `python tests/install_hyperv.py --ref HEAD --force-cn --cross-disk`。每台新虚拟机挂载 40 GiB 原系统盘、32 GiB 目标盘和 512 MiB 数据盘，核对原系统样本文件、数据盘整盘 SHA-256 和新系统 PTUUID。先观察自然启动结果。若 BIOS 仍进入原系统，测试会关机后仅交换本轮两块 IDE 测试盘的顺序，再验证重启和冷启动。报告中 `boot_selection` 区分自动与手动选盘。

默认交换机无法出网时，可以使用已有的专用内部交换机和 NAT，追加 `--switch TEST --network 172.26.237.0/24 --dns 223.5.5.5`。请替换为实际交换机、独立网段与 DNS，网关为 .1，测试机使用 .10 与 .11，不能与其他设备或测试轮次共用这两个地址。测试驱动不创建或删除宿主机网络。

日常重跑只需执行第二行。`--ref` 可传提交号或分支名。脚本锁定该提交后用 `git archive` 导出源码，
未提交的改动不会送入虚拟机。也可以从可信的维护检出运行测试驱动，以 `--source` 指向另一个候选检出。

默认复用 `D:\reinstall-hyperv\base.vhdx`，其内容须为能从 BIOS 和 UEFI 启动的 Ubuntu 24.04 x86_64 官方云镜像。
首次准备时，从 [Ubuntu 云镜像发布目录](https://cloud-images.ubuntu.com/releases/noble/release/)
下载 `ubuntu-24.04-server-cloudimg-amd64.img` 和 `SHA256SUMS`。核对 SHA-256，将镜像保存为下列路径后执行：

```powershell
qemu-img convert -f qcow2 -O vhdx -o subformat=dynamic D:\reinstall-hyperv\ubuntu-base.img D:\reinstall-hyperv\base.vhdx
qemu-img compare -f qcow2 -F vhdx D:\reinstall-hyperv\ubuntu-base.img D:\reinstall-hyperv\base.vhdx
```

也可以用 `--base` 指定已准备好的独立 VHDX。每轮在 `D:\reinstall-hyperv\<提交前缀>-<运行编号>` 下分别创建
Gen 1 BIOS 和 Gen 2 UEFI 虚拟机，各使用一块新的 32 GiB 虚拟硬盘。默认并行，内存不足时加 `--serial`。
默认布局为 root 12 GiB、`/boot` 2 GiB、`/home` 2 GiB、`/opt` 3 GiB，其余空间给 `/data`。
还可用 `--layout mount-only` 单独覆盖旧单分区参数。其他布局见 `--help`。
涉及国内镜像源的更新时，加 `--force-cn` 强制走国内模式，并核对实际生效的 Ubuntu `noble-security` 索引全部来自南京大学镜像。

测试使用自定义 SSH 端口，验证首次启动、内核重装后重启和卸下 NoCloud ISO 后的冷启动，
并检查固件模式、分区大小、UUID 挂载及文件权限。
每轮根目录的 `result.json` 记录提交号和两组结果，`bios`、`uefi` 子目录存放安装和测试日志。
两组通过时命令返回 0。成功的虚拟机会关机，失败的虚拟机保留现场。
复查完毕后可在 Hyper-V 管理器删除该轮虚拟机，再清理对应目录。

## 测试与打包

```sh
python3 tests/test_partitions.py
PARTITION_SHELL='busybox ash' python3 tests/test_partitions.py
shellcheck -s bash disk-guard.sh partition-layout.sh partition-plan.sh tests/loop-layout.sh
bash -n reinstall.sh
bash -n trans.sh
python3 tools/build-bundle.py
```

离线测试使用命令替身拦截磁盘写入。GitHub Actions 另使用临时 loop 镜像测试分区、格式化和挂载，
不连接用户服务器。完整安装与启动仍需在可清空的测试环境中验证。

发布包位于 `dist/`，包含提交信息及 SHA-256 清单；未提交工作区的包标记为开发版。
使用同一版本的入口、安装脚本、分区模块和 `UPSTREAM_COMMIT`，勿只下载入口脚本。
临时目录和打包产物不提交到仓库。

### 双盘 MD 回归

在上述管理员环境中对同一提交分别执行以下命令。每次创建两台全新虚拟机，每台有两块系统测试盘和两块独立数据阵列成员盘。

```powershell
python tests/install_hyperv.py --ref HEAD --raid 0 --force-cn
python tests/install_hyperv.py --ref HEAD --raid 1 --force-cn
```

第一组覆盖新建 RAID0、同级重建、转 RAID1、分别仅从一块成员盘的副本启动、恢复原盘对、解除阵列。第二组覆盖新建 RAID1、同级重建、转 RAID0。检查每次安装后的挂载、内核维护重启、冷启动和独立数据盘整盘哈希。降级测试从关机且同步完成的原盘分别复制，禁止将分开写入的降级副本重新组成阵列。保留各轮 `result.json` 和安装日志。
