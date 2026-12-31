# 维护与发布

正式入口为 main 分支的 `LoonKit.lcf`；个人测试入口为 beta 分支的 `beta/LoonKit.lcf`。

## 配置与资源

- `build/profile.json`：正式配置的唯一结构化源，包含策略组、规则顺序、固定资源 URL 与服务登记。
- `build/release_spec.json`：当前版本和历史配置摘要台账。
- `scripts/profile_model.py`：模型验证与确定性渲染。
- `scripts/release_engine.py`：由模型生成配置、资源清单及当前 checksum。
- `build/release_manifest.json`：自动生成的现役规则顺序、归属、数量及摘要。
- `build/runtime.lock.json`：配置 → 插件 → 脚本及规则、图标的完整固定依赖图。
- `build/sources.lock.json`：独立保留的历史编译输入证明。

修改配置时编辑模型，资源必须先发布到固定 Git commit。生成器在写入前检查未定义策略、重复名称、循环引用、FINAL 与宽泛规则顺序：

```bash
python3 scripts/release_engine.py --write
# 仅在审阅资源变更后显式更新依赖证据
python3 scripts/runtime_assets.py --write
python3 scripts/verify_release.py --check --remote
```

生成的 manifest 无需手工维护。只读检查不会更新配置、清单或资源锁。

## 诊断源码与构建

可编辑源码位于 `src/diagnostics/`：

- `common.js` 统一节点上下文、策略组解析及请求处理。
- `node.js`、`network.js`、`media.js` 分别处理三项诊断。
- `Network_Diagnostics.plugin` 定义面向用户的名称、说明与手动入口。

`scripts/build_diagnostics.py` 将公共代码内联到三个独立脚本；客户端无需额外加载公共模块。输出固定使用 `release/diagnostics/` 和 `release/Network_Diagnostics.plugin`，日常维护无需新增日期目录。

更新诊断按依赖顺序进行：

1. 修改源码，运行 `python3 scripts/build_diagnostics.py --write --scripts-only`，提交源码和脚本输出。
2. 将该脚本提交填入 `build/diagnostics.json` 的 `script_commit`，运行 `python3 scripts/build_diagnostics.py --write`，再提交插件。
3. 将插件提交 URL 填入配置模型，重新生成配置并审阅更新资源锁。
4. 运行完整校验与诊断回归。

两次资源提交用于避免配置或插件引用其尚未存在的自身提交。所有正式资源均固定到 40 位 commit，禁止使用 main、分支名或浮动标签。

## 验证

```bash
python3 scripts/source_lock.py --check
python3 scripts/build_diagnostics.py --check
python3 scripts/verify_release.py --check --remote
python3 scripts/license_audit.py --check
python3 scripts/test_suites.py current
node --test tests/diagnostics*.test.cjs
# 包含 Beta 的完整维护回归
python3 scripts/test_suites.py all
```

诊断测试从正式配置和资源锁解析实际插件、脚本及摘要，不写死版本目录。CI 还在隔离 Git 副本中连续模拟两次升级。设备体验仍由维护者在 Loon 实机验证；自动化结果仅代表相应的离线或远程资源检查。

## 只修改文档时

README、操作指南、规则说明或诊断说明的文字更新**不需要启动下一版本生成器**。在独立分支修改相应 Markdown，并同步调整直接依赖这些文案的回归测试；运行 `python3 scripts/check_readme_presentation.py` 和 `python3 scripts/test_suites.py current`，由 CI 验证链接及现役配置契约。

将仅文档的 PR 合并到 `main` 后，Production CI 仍会运行，继而触发发布工作流；现行发布流程若检测到对应版本的 GitHub Release 已存在，会跳过重复发布。**不要因为一次文档合并而创建新 tag、覆盖既有 Release 或改动资源摘要**。具体历史发布内容以各版本的 Release Notes、SHA256 和 Git tag 为准，不回写历史发布产物。

## 正式版滚动规则更新

`Stable Rolling Rules` 每日检查正式版现役资源，不再以旧 Beta 为更新基线。它复用原有来源、补充独立服务来源并按当前策略组重新归属；DomesticAI 保留明确的维护范围，不假定未经验证的上游。逐条验证新增规则，隔离宽泛 IP、关键词、归属冲突、历史主动排除及无法确认来源的规则。只自动移除由滚动机制引入且连续两次完整检查已消失的规则。

候选通过生产回归后只推送到隔离分支；远程字节校验通过才向受保护的 main 提 PR。请用 **merge commit**，使配置固定的资源提交始终可达。合并后的 main 再跑完整 Production CI，只有成功的 push 检查才能由 Publish Verified Stable Release 发布该 SHA。未合并前不更新订阅、不发 tag。已有滚动 PR 未解决时不会再开一份。已有 tag、历史规则文件和客户端入口保持不变。用户开启原配置地址的托管更新即可接收新版本，不需重新导入或逐次确认。首次登记无历史输入的新来源以完整快照为初始基线，避免重新引入已被人工排除的规则。

**无人值守合并：** 使用只安装在本仓库的 GitHub App，工作流在候选通过验证后才申请短效 installation token。无须授予 Actions 自动批准 PR 的权限，也不使用维护者 PAT。一次性配置：

1. [新建私有 GitHub App](https://github.com/settings/apps/new)，Homepage 填仓库地址、不启用 webhook；Repository permissions 仅 **Contents、Pull requests 读写**，**Actions、Checks、Commit statuses 只读**。Install App 时选 Only select repositories → loonkit。不要将 App 加入 branch protection 或 ruleset 的 bypass 列表。
2. 在[仓库 Actions 变量](https://github.com/YohakuSama/loonkit/settings/variables/actions)保存 `LOONKIT_ROLLING_APP_CLIENT_ID`（App 的 Client ID，不是 App ID）。在 App 的设置页生成私钥，把完整 PEM 直接保存至[仓库 Actions secret](https://github.com/YohakuSama/loonkit/settings/secrets/actions/new)，名称 `LOONKIT_ROLLING_APP_PRIVATE_KEY`；不要提交、粘贴到聊天或记录到日志。
3. 在 [Stable Rolling Rules](https://github.com/YohakuSama/loonkit/actions/workflows/rules-update.yml) 的 main 分支运行一次。真实 `production` 通过、候选和 main 基线不变、所有必需审批已满足时才正常 merge；此 App 不批准自己的 PR。没有规则变化时不重复发版。

缺少配置时，无变化或有待处理 PR 的定时任务正常退出；有新候选时会在创建分支前明确报错。人工 workflow_dispatch 仍可生成隔离候选；默认 GITHUB_TOKEN 如被仓库禁止创建 PR，会保留 compare 链接供维护者正常提 PR。无需改变该权限开关。先通过真实 CI 再用 merge commit 合并；不要 squash、rebase、强推。遇到 main 已前进、候选改写或 CI 失败，审查或关闭旧 PR，再从最新 main 重跑。

## 创建下一版本

在干净 Git 工作树运行：

```bash
python3 scripts/release_engine.py --start-next v7.0.17
```

命令预检当前发布，记录前一版本摘要，并生成下一版配置、清单、checksum 与发布说明。配置模型和资源引用继续使用原值，不生成旧配置基线或新维护脚本。随后补充发布说明并执行上述验证。

普通写入异常会回滚；多文件更新不具备断电级原子性，以通过 CI 的 Git commit 为发布单位。已有版本标签和 Release 不重复改写。

## 历史兼容

旧正式版本通过 Git tag/commit 恢复，例如 `git show v7.0.9:LoonKit.lcf`。历史客户端的固定 Raw URL 保留在原提交中。

工作树仍保留 Beta、历史编译输入、许可证证明及独立规则回归实际使用的基线；已替代的正式配置补丁、生成基线和旧诊断副本已移除。历史输入证明与当前运行资源锁各自记录明确范围。

[更新记录](./CHANGELOG.md) · [规则审阅](./RULE_SAFETY.md) · [第三方许可](./THIRD_PARTY_NOTICES.md)
