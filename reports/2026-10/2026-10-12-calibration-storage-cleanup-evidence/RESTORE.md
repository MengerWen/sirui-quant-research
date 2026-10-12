# 计算临时材料恢复

先核对 SHA256SUMS。plan.json.gz 解压后保存全部原路径、大小及 SHA-256。普通文件从 hot-files.tar.gz 的 archive_member 恢复；相同内容共用一个成员。retained_source 文件从对应持久 F40 归档的 member 恢复，先核对归档和成员哈希。只向新目录恢复，不覆盖运行路径。links 为原导航链接，映射到新目录后核对目标再重建。orphan sockets 是已退出进程的 IPC 端点，无数据文件可恢复。

解压到新目录后，按 compressed-plan.json 核对 plan.json 的原始 SHA-256，再使用恢复映射。
