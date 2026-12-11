![video_spider](https://socialify.git.ci/ihmily/DouyinLiveRecorder/image?font=Inter&forks=1&language=1&owner=1&pattern=Circuit%20Board&stargazers=1&theme=Light)

## 💡简介
[![Python Version](https://img.shields.io/badge/python-3.11.6-blue.svg)](https://www.python.org/downloads/release/python-3116/)
[![Supported Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20Linux-blue.svg)](https://github.com/ihmily/DouyinLiveRecorder)
[![Docker Pulls](https://img.shields.io/docker/pulls/ihmily/douyin-live-recorder?label=Docker%20Pulls&color=blue&logo=docker)](https://hub.docker.com/r/ihmily/douyin-live-recorder/tags)
![GitHub issues](https://img.shields.io/github/issues/ihmily/DouyinLiveRecorder.svg)
[![Latest Release](https://img.shields.io/github/v/release/ihmily/DouyinLiveRecorder)](https://github.com/ihmily/DouyinLiveRecorder/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/ihmily/DouyinLiveRecorder/total)](https://github.com/ihmily/DouyinLiveRecorder/releases/latest)

一款**简易**的可循环值守的直播录制工具，基于FFmpeg实现多平台直播源录制，支持自定义配置录制以及直播状态推送。

首次运行前，将 `config/config.example.ini` 复制为 `config/config.ini`，再填写本机 API Key、Token、Cookie 和推送凭证。`config/config.ini` 已加入 `.gitignore`，不得提交到仓库。

### 本机可视工作台

项目提供本机运行总览、直播间配置、内容检索和运行诊断界面。在项目根目录运行 `python ui/server.py`，再打开 `http://127.0.0.1:8765`。界面仅绑定本机，不显示 Cookie、API 密钥或直播间原始链接。详细说明见 [ui/README.md](ui/README.md)。

</div>

## 😺已支持平台

- [x] 抖音
- [x] TikTok
- [x] 快手
- [x] 虎牙
- [x] 斗鱼
- [x] YY
- [x] B站
- [x] 小红书
- [x] bigo 
- [x] blued
- [x] SOOP(原AfreecaTV)
- [x] 网易cc
- [x] 千度热播
- [x] PandaTV
- [x] 猫耳FM
- [x] Look直播
- [x] WinkTV
- [x] TTingLive(原Flextv)
- [x] PopkonTV
- [x] TwitCasting
- [x] 百度直播
- [x] 微博直播
- [x] 酷狗直播
- [x] TwitchTV
- [x] LiveMe
- [x] 花椒直播
- [x] 流星直播
- [x] ShowRoom
- [x] Acfun
- [x] 映客直播
- [x] 音播直播
- [x] 知乎直播
- [x] CHZZK
- [x] 嗨秀直播
- [x] vv星球直播
- [x] 17Live
- [x] 浪Live
- [x] 畅聊直播
- [x] 飘飘直播
- [x] 六间房直播
- [x] 乐嗨直播
- [x] 花猫直播
- [x] Shopee
- [x] Youtube
- [x] 淘宝
- [x] 京东
- [x] Faceit
- [x] 咪咕
- [x] 连接直播
- [x] 来秀直播
- [x] Picarto
- [ ] 更多平台正在更新中

</div>

## 🎈项目结构

```
.
└── DouyinLiveRecorder/
    ├── /config -> (config record)
    ├── /logs -> (save runing log file)
    ├── /backup_config -> (backup file)
    ├── /douyinliverecorder -> (package)
        ├── initializer.py-> (check and install nodejs)
    	├── spider.py-> (get live data)
    	├── stream.py-> (get live stream address)
    	├── utils.py -> (contains utility functions)
    	├── logger.py -> (logger handdle)
    	├── room.py -> (get room info)
    	├── ab_sign.py-> (generate dy token)
    	├── /javascript -> (some decrypt code)
    ├── main.py -> (main file)
    ├── ffmpeg_install.py -> (ffmpeg install script)
    ├── demo.py -> (call package test demo)
    ├── msg_push.py -> (send live status update message)
    ├── ffmpeg.exe -> (record video)
    ├── index.html -> (play m3u8 and flv video)
    ├── requirements.txt -> (library dependencies)
    ├── docker-compose.yaml -> (Container Orchestration File)
    ├── Dockerfile -> (Application Build Recipe)
    ├── StopRecording.vbs -> (stop recording script on Windows)
    ...
```

</div>

## 🌱使用说明

- 对于只想使用录制软件的小白用户，进入[Releases](https://github.com/ihmily/DouyinLiveRecorder/releases) 中下载最新发布的 zip压缩包即可，里面有打包好的录制软件。（有些电脑可能会报毒，直接忽略即可，如果下载时被浏览器屏蔽，请更换浏览器下载）

- 压缩包解压后，在 `config` 文件夹内的 `URL_config.ini` 中添加录制直播间地址，一行一个直播间地址。如果要自定义配置录制，可以修改`config.ini` 文件，推荐将录制格式修改为`ts`。
- B站 UP 主投稿与图文动态监控：在 `URL_config.ini` 中另起一行填写 UP 主空间链接，例如 `https://space.bilibili.com/2137589551,UP主名字`。每次项目启动时记录监听起始时间，只处理该时刻之后发布的视频投稿和图文动态；具体时间会写入启动日志。程序按配置的轮询间隔轮询。视频会下载到 `downloads/B站动态/UP主名字/UP主名字_发布时间/`；视频下载使用两个后台工作线程，逐字稿与 DeepSeek 总结也进入独立队列，下载和分析都不会阻塞监听新动态。每条视频会并行下载完整视频与单独音轨；音轨就绪后即可启动转写，完整视频下载结束后再进入画面分析。音轨独立下载失败时回退到完整视频下载后转写，这会使该条任务变为串行。启用语音分离时，音轨按重叠窗口分块分离并进入有界转写队列，分离和转写可流水线推进；故障时保留逐字稿状态供任务重试。并行获取音轨会增加音频流量。网络超时会延长等待时间、自动重试并续传，失败任务会在后续轮询重试。投稿会先按 P 序号分别生成逐字稿、分 P 总结和思维导图，只有一 P 时也按分 P 处理；总结包含一分钟速览、关键数据卡片、观点变化追踪、重点片段、疑问与待验证清单、字幕专有名词校对记录，并为有时间戳的语音导出可搜索 SRT 字幕。观点变化只参考同一账号较早一期已保存总结；无可比来源时明确标记。字幕同时保留原始版与校对版，只有 ASR 原词、校对候选和同时间附近画面文字一致且置信度高时才自动修订，其余保留原文并列入待核记录。关键数字只从原始口播或画面材料提取，无法确认时标记待核对。投稿后 7 天内以退避间隔检查新增分 P，发现后只下载和处理新增 P，并更新合并逐字稿。仅当出现至少 2P 时，完整总结才等待至少 45 分钟没有新增且连续两次检查稳定后生成并提交一次，不再在每次新增分 P 后重复推送。图文动态会保存文字和图片原文件，并在 `动态原文.md` 中嵌入本地图片；这些原图仅保存在本地，不推送到 B 站或微信；DeepSeek 总结由后台队列处理。视频下载需要安装 `requirements.txt` 中的 `yt-dlp`。B 站登录 Cookie 复用 `config.ini` 的 `[Cookie]` → `b站cookie` 配置项。
- 抖音主页与直播间按地址区分：`live.douyin.com/直播间ID` 用于直播录制；`www.douyin.com/user/用户sec_user_id` 用于 UP 主作品动态监听，即使主页行没有 `UP主:` 备注也不会当作直播间。可在主页地址后写 `,UP主: 显示名称`。主页监听先从公开页面解析作品并建立基线；作者身份无法确认时核对作品详情，必要时回退到带签名的作品列表接口。无法确认列表时记录失败并重试，不将空结果视为无更新。视频和图文保存在 `downloads/抖音动态/显示名称/`，视频复用逐字稿、画面分析及总结流程，图文保存正文与图片并生成总结。首次扫描中没有发布时间的作品只建立基线，此后新出现的作品 ID 才进入处理队列。通知入队失败会持久化并重试，不重复下载和转写。轮询间隔使用 `[B站动态监听]` 的配置；公开主页和接口可能受抖音登录及风控限制，可配置 `[Cookie]` 的 `抖音cookie`。工作台可以添加、编辑和停用该账号。
- 抖音抓取失败日志会分别写明“主页”“作品接口”和必要时的“浏览器”错误原因。接口返回 `HTTP 403` 时，程序会尝试用本机 Chrome 加载主页，读取页面实际请求到的作品列表；可用 `DOUYIN_CHROME_PATH` 指定 Chrome 可执行文件。三种方式均失败时保持原有基线并退避重试。更新代码后需重启主程序；之后直接修改 `config/config.ini` 的 `[Cookie]` → `抖音cookie` 即可在下轮轮询时生效，并清除之前的抓取退避。
- 更新 Cookie 后可运行 `.venv/bin/python scripts/check_douyin_profile.py` 单次验证。它不下载作品、不修改监听基线，输出会隐藏 Cookie 和请求地址；使用代理时可在本机设置 `DOUYIN_PROXY` 环境变量。浏览器回退需要 Node.js、项目依赖和可启动的 Chrome。
- 抖音作品监听的发布时间起点为每次项目启动时间（北京时间），启动日志会记录具体时间；已有作品 ID 仍按状态文件去重，早于本次启动时间的作品不会进入处理队列。没有发布时间的作品继续按首次发现基线处理。

  指定视频可单独下载：`.venv/bin/python scripts/download_douyin_video.py 'https://www.douyin.com/video/作品ID' -o downloads/指定视频`。独立命令使用 `yt-dlp`；自动监听已有可信媒体地址时先尝试直接下载，失败后回退到 `yt-dlp`。如需登录态，可通过本机环境变量 `DOUYIN_COOKIE` 提供。该命令仅下载媒体，自动监听到的视频仍会进入转写、画面分析与总结。

  主页解析、基线去重和按作品下载参考了 [Syuanya/douyin_monitor](https://github.com/Syuanya/douyin_monitor) 的模块划分，在本项目内实现，无需另起桌面应用或 DTK 服务。实际抓取仍取决于抖音公开页面及账号登录状态。
- B站动态发布：发布队列复用 `[Cookie]` → `b站cookie`，需包含 `bili_jct`。所有推送不再拼接单独标题，正文不包含总结文本。B 站只发送简短标识、总结图片和思维导图，不发送逐字稿；微信另外发送逐字稿 Markdown 文件。检测到 UP 主视频投稿或图文更新时不单独提醒，处理完成后仍会发布总结结果。视频分 P 正文首行为“原动态标题_分段总结_XP”，合并结果正文首行为“原动态标题_完整总结”；图文总结首行为“原动态标题_完整总结”，之后附 UP 主、类型、发布时间和原动态链接。B 站发布渠道仅接收 B 站动态监控的投稿和图文总结；直播状态、直播总结、抖音作品与 ETF 日报不会发布到 B 站，启用微信时仍由微信渠道接收。动态按普通公开动态直接发布，图片先上传到 B 站，网络请求由后台队列处理，不阻塞录制、下载和总结。
- 以上步骤都做好后，就可以运行`DouyinLiveRecorder.exe` 程序进行录制了。录制的视频文件保存在同目录下的 `downloads` 文件夹内，每场直播会单独存放到以主播名和开播时间命名的子文件夹中，例如 `主播名_2026-12-01_22-09-12`。只有同一主播在同一秒产生重名目录时，才会追加 `_001` 等编号。
- B站动态监听与直播监听分别运行：动态监听在发布渠道就绪后立即启动自己的线程和 UP 主请求池，不等待直播间扫描、排队或录播处理；动态轮询读取 `[B站动态监听]` 的 `轮询间隔(秒)`（默认 120 秒，最低 30 秒），直播间继续读取 `[录制设置]` 的 `循环时间(秒)`。B站动态失败只影响对应 UP 主的退避，不改变直播检查频率；两者仍共用本机网络和 B站服务的可用性。
- B站后台网络：动态监听、原图/视频下载和动态发布默认直连，不自动继承系统或环境变量代理。需要代理时，在 `[录制设置]` 填写 `代理地址`，开启 `是否使用代理ip(是/否)`，并在 `使用代理录制的平台(逗号分隔)` 中加入 `bilibili`；也可沿用 `额外使用代理录制的平台(逗号分隔)` 的规则。修改后重启程序。明确配置的代理失效时按 UP 主退避后再试，不自动切换直连；`ProxyError` 表示代理链路连接失败，需检查代理服务、端口和转发规则，不代表 B 站接口已拒绝请求。
- 失败隔离：代理连接失败时结束当前 UP 主本轮请求，按该 UP 主单独退避，继续检查后面的 UP 主；同一 UP 主的某条动态处理失败也不跳过其余动态。下载、转写和发布异常只影响当前任务，即使错误状态文件写入失败，工作线程仍继续。抖音作品和 B 站单条投稿的失败次数会持久化，首次失败约 2 分钟后重试，第二次约 10 分钟后重试，第三次失败后停止自动重试并在 `处理状态.md` 标记人工核对，避免同一内容无限下载、转写和推送。B 站已成功的分 P 推送按投稿 ID 和 P 序号记录，后续只重试失败分 P，已发布分 P 不再重复发动态。B站发布限流任务移入延后重试列表，新任务优先，仍遵守账号级最小发布间隔；结果不明的发布不自动重发。微信只选择已经到重试时间的任务，等待重试或异常任务不挡住后面的通知；数据库短暂不可用时自动等待恢复，未确认发送项会隔离，避免重复发送。账号凭证失效、服务端会话限制或整块磁盘不可用等共同故障仍可能暂停对应渠道，录制与其他渠道继续。
- 微信推送：默认关闭，复用上述事件的正文、字段、触发时机和本地图片，支持扫码绑定、会话恢复、独立队列和失败隔离。配置与操作见下方“微信推送”。
- 后台并发：UP 主监听有 4 个工作线程，新增分 P 检查另有 2 个；视频下载、视频转写、视频总结、图文下载、图文总结各有独立队列和 2 个工作线程。每场直播的音频读取、实时转写、分段复核和分段总结分开执行，复核与总结各有 2 个工作线程。单个实时转写窗口失败时继续后续窗口，原音频仍交给复核；某段复核/总结较慢时，其他段可先完成，段号仍按原始时间排列。直播下播后在后台等待本场上游完成并生成最终总结，监听线程立即继续下一场。B 站与微信分别用 2 个上传线程准备附件，最终提交各走独立发送队列；慢附件上传不会占住其他通知的发送线程。
- 分段推送时机：修复了原先把最新一段留到下一段完成或下播才推送的逻辑。录制中的完整分段在总结与思维导图就绪后立即入队，不再等待下一段；下播产生的不足整段的尾段仍在下播通知入队之后推送。每段只入队一次，正文使用该段实际序号；快段可以先于慢段入队，但每条通知内部始终保持“正文、总结图片、思维导图、逐字稿 Markdown”的顺序。
- 录制转码只扫描本场录制文件名前缀匹配的 `.ts` 文件，转 MP4 入口额外限制为 `.ts/.flv/.mkv`，跳过 Markdown、图片、字幕和已有 MP4；目标已存在时不等待覆盖确认，不删除转换失败的源文件。B 站发布入队时保存图片临时副本，上传完成后清理，避免原图被后续处理改写或删除导致上传失败。
- 总结响应检查 `finish_reason`、JSON 完整性和总结/思维导图字段。被截断、空响应或格式异常会重试；遇到输出长度上限时扩大重试预算。整场直播及 B 站多 P 合并总结若两次仍失败，会按顺序使用已保存的逐段总结（缺失时使用对应逐字稿）再试一次。完整 JSON 中的原始换行可兼容解析，不猜补被截断的引号或内容。失败时保留逐字稿并记录状态，不将错误提示作为总结图片发布，后续任务继续。模型服务仍可能返回无效内容，不能保证每次生成成功。参见 [DeepSeek JSON 输出说明](https://api-docs.deepseek.com/guides/json_mode/)；本地代码修改需要重启进程才生效，旧进程不会自动重新加载。
- 空思维导图也判为无效结果，不再生成“内容总结见配套 Markdown 文件”的占位图片；没有识别到语音时跳过整场总结和推送并写入状态文件。历史失败总结和图片不会因代码升级自动恢复或补发。
- 并发边界：线程数有限，所有同类工作线程繁忙时后续任务仍会排队；同一内容必须先下载、转写，再总结、推送，不跳过依赖。实时音频窗口保持时间顺序。B 站仍遵守账号发布间隔，微信仍受服务端会话限制。未完成的 B 站任务 ID 和失败次数会持久化，重启后只在退避时间到达时继续有限重试；达到三次后保留本地材料并停止自动重试。直播录制程序非零退出后至少等待 60 秒再检查主播状态，避免同一场直播被快速拆成多个短场次。B 站发布队列与直播后台收尾仍在内存中，退出进程会中断它们，不能承诺崩溃后自动补发。机器算力、内存或磁盘耗尽属于共同故障，不能靠增加线程消除；多路直播时可调低复核模型以减少资源占用。
- 直播转写、总结和思维导图默认开启。模型设为“自动”时，Apple 芯片 Mac 使用 `mlx-whisper` 与 `large-v3-turbo`，实时转写和分段复核共用同一模型，减少 MLX 模型切换；其他设备使用 `faster-whisper`，实时模型为 `small`、分段复核为 `medium`。首次识别时会下载相应模型。可在工作台或 `[直播转写总结]` 中手动选择模型。请在 `[DeepSeek]` 中填写 `API_Key`。可在 `[直播转写总结]` 的 `识别热词` 中用逗号添加主播名、英文缩写和专业词，帮助模型识别专有名词。MLX 进入 Whisper 前会执行 Silero VAD；阈值、最短/最长语音片段、静音间隔和补白均可在 `[直播转写总结]` 调整。逐字稿会持续更新，下播后生成 `直播逐字稿.md`，逐字稿不再转为 PNG；每段结束后复核并更新该段文字，再生成以片段开始时间命名的 `主播名_片段开始时间_逐段总结.md`、同名 PNG 与 `主播名_片段开始时间_逐段思维导图.png`。下播后还会生成 `整场直播总结.md`、同名 `整场直播总结.png` 和 `整场直播思维导图.png`。直播分段、整场直播、B站视频分 P 及合并逐字稿均保留 Markdown 文件，只有微信推送这些 `.md` 文件，B站不推送逐字稿。`内容总结.md` 等总结仍生成 PNG，思维导图生成逻辑不变。分段复核更耗算力；设备资源不足时可将 `分段复核模型` 调低为 `small` 或关闭。
- 新生成的直播与 B 站视频总结在标题和场次信息后、正文前添加“内容时间索引”；片段起止时间分别引用逐字稿中对应语音行的起点和终点，多 P 视频标出 P 编号。只有起止时间均可核对时才显示完整时间范围；终点无法确认时标为“结束时间待核对”，不按下一个主题或视频末尾推算。画面时间点不用于推断主题边界。总结 Markdown 和总结图片均包含该索引，思维导图照常生成。
- 配置 DeepSeek API 后，直播分段与整场、B 站动态视频（单 P、分 P 和合并投稿）、抖音动态视频的总结前都会先用模型校对带时间戳的逐字稿，另存 `*_校对稿.md` 和 `*_校对稿_修改记录.md`，原始 ASR 逐字稿不覆盖。只采纳原句定位明确且数字、单位和方向词不变的修正；服务失败时使用原文，并在记录中注明失败批次、时间范围、脱敏原因和下次续跑点。不确定的专有名词会按视频时间列入“待回听专有名词”，不自动修改；模型没有重新听音频，需人工回听确认。总结新增“观点与数据核准”七列表格；标记“资料支持／资料相反”的 Tushare 行情必须逐字段对应同一对象、指标、数值单位和交易日期，且可追溯口播时间与来源编号。其他资料、检索摘要和口径日期不符的说法标为待核，预测标为主播观点。外部检索需要在 `[总结检索]` 中启用并配置相应来源，未检索到资料时明确显示未进行外部核准。此步骤会增加模型调用次数和处理时间。
- 核准表的确定性结论还会回查所引 P 和口播时间行；对象、指标、数值和单位必须出现在同一口播分句内，且否定词和涨跌方向必须与口播一致。中文数字也会规范为明确数值，例如“一千点”与“1000点”。错引或字段、来源、日期不符时，该行自动降为“待核”，并写明稳定原因对应的对象、日期、指标数值、单位、口播句或来源编号问题，无效资料编号会移除。表内显示“表内主张／已逐字段核准／待核／核准率”，并统计逐字稿中带数值的口播时间点有多少尚未列入核准表；该统计不代表逐字稿全部观点都已被抽取。其他正文继续生成，思维导图改由修订后的总结提炼。完整直播和多 P 投稿会复用经过校验的分段校对结果，仅对未覆盖或已变动的语音行再次请求模型；重试与离线重新生成也遵循相同规则。逐字稿校对按语音时间挑选附近画面，而非给每批次重复提供视频开头的画面。多 P 视频的待回听记录注明 P 编号及视频文件名，方便定位原声。校对每次最多运行约 180 秒，成功批次保留断点供下次续跑；总结单任务约 360 秒预算，超时保留逐字稿和错误状态，后续可重试。
- 背景歌曲过滤：直播及 B 站、抖音等已录制视频转写可通过 `config/config.ini` 的 `[直播转写总结]` → `是否启用语音/歌曲分离模型(是/否)` 开关控制：设为“是”时执行分离，设为“否”时跳过。修改后重启主程序生效。开启时 Cocktail-Fork MRX 将混合音频分为说话声、音乐和音效，ASR 只接收说话声轨，原始视频/TS 录像不修改。Apple Silicon + Python 3.11+ 使用 `uv sync --extra audio-separation` 或 `pip install -r requirements.txt` 安装时会一并安装分离模型与音频 I/O 依赖；分离库从上游 GitHub 安装（PyPI 索引当前没有可用发行版），因此安装时需要 Git 和 GitHub 网络访问。首次使用会下载 `语音/歌曲分离模型` 指定的模型，默认 `mlx-community/Cocktail-Fork-MRX`，MIT 许可、本地运行、不需 GPU 或模型访问申请。分离模型会增加识别延迟与内存占用；安装/模型加载失败时会记录原因并回退原音频，不中断转写或录制。MLX 转写会先执行语音活动检测，只把实际说话区间送入 Whisper；复核和录像转写不继承上一窗口文本，避免静音幻觉和跨窗口复读。

直播和 B 站动态中的视频会从本地录制文件按时间抽取画面、OCR 可见文字，保存 `*_画面证据.md` 及关键帧，并将时间戳证据并入对应分段、分 P 及整场总结。直播按录制分段采样；B 站视频每 P 按 10 分钟窗口采样。逐字稿提到“看图”“屏幕”“这一页”等时重点抽帧，每窗口最多处理 8 帧；持续口播且没有画面提示时先做至多 2 帧 OCR 巡检，若巡检发现明显画面或文字变化，就自动补采并启用已配置的视觉模型，合计仍不超过 8 帧；没有可识别语音的时间窗口仍做完整画面分析。两秒以上的短片段至少尝试覆盖开头和结尾；如果关键帧被清理，会从原视频重建，视频暂时不可读时可复用已保存的文字证据。逐字稿修正后会重新计算相应窗口。B 站视频保存 `*_画面证据_片段NNN.md`，完整画面记录合并到该 P 的证据文件。送入总结模型的画面文字按时间均匀压缩，避免长视频只覆盖开头。直播正在写入的文件暂时无法读取时，结束后会再补采；画面分析失败不阻塞转写。macOS 使用系统 Vision OCR，Docker 镜像安装了简体中文 Tesseract；其他本机系统需自行安装 `tesseract` 与 `chi_sim` 语言包。可在 `[视频画面分析]` 配置支持 OpenAI 兼容图片输入的视觉模型，以增加图表与动作描述；默认关闭，无模型时仍执行抽帧和 OCR。短暂出现的画面仍可能未被采到。

自动补采优先识别画面结构或标题变化；股价、时钟等数字的常规跳动不会单独触发补采，巡检帧的 OCR 结果仍保留在画面证据中。

长视频某个时间窗口暂时无法抽帧时，下次处理会重试该窗口。工作台的“重试整场总结”会读取已保存的画面证据和分段总结；所有总结图片与思维导图生成完成后才标记成功，不自动推送。成功后已解决的整场总结报错会移入 `转写状态历史.txt`，其他转写错误仍留在 `转写状态.md`。
- 直播实时转写使用独立音频连接；如果这条连接先于录制结束而中断，不会立即将不完整的末段当成下播总结。录制收尾会核对本地文件时长，从中断所在分段重转并补齐后续分段，再生成整场总结。补转写或总结失败时工作台标记对应阶段失败，并在 `转写状态.md` 记录原因，不把旧文件当成完整结果。历史场次可运行 `.venv/bin/python -m src.repair_live_transcript "场次目录" --summaries` 补转写并重新生成受影响的分段与整场总结；缺少总结密钥时只补逐字稿。已有逐字稿需要应用新的 VAD/解码逻辑时，运行 `.venv/bin/python -m src.repair_live_transcript "场次目录" --force-retranscribe --summaries`；也可用 `--retranscribe-from N` 只从第 N 段开始重建。若浏览器图片渲染器不可用，总结和思维导图改用本地图片回退。
- 已保存的 B 站或抖音视频可用 `.venv/bin/python scripts/retranscribe_recorded_video.py "视频场次目录"` 强制重新识别并刷新分 P 与整条视频总结。所有分 P 先在临时文件完成，任一 P 失败时保留旧逐字稿；总结刷新完成前会保留 `总结已过期.md` 标记，不调用外部推送渠道。若浏览器图片渲染器不可用，总结和思维导图改用本地图片回退。
- 若逐字稿已补齐，但某些分段总结或整场总结失败，可运行 `.venv/bin/python scripts/retry_live_summary.py "场次目录" --proxy http://127.0.0.1:7890` 先补缺失的分段总结，再补整场总结和思维导图，无需再次转写；已有整场总结须显式加 `--force` 才会覆盖。若要重做已存在的第 N 段，再加 `--refresh-segment N`。`--proxy` 用于模型请求，外部检索仍读取 `[总结检索]` 中的代理地址。
- 李大霄直播，以及李大霄、奇点财情、censensr 的 B 站视频和图文动态总结会加入股市语境：分清 A 股、港股、美股及外围市场，区分事实、主播判断与网友提问，不凭点位猜指数或补造跨市场影响。李大霄另有主播专属市场规则：未明确指出市场的“大盘”“市场”“银行”“券商”等优先按 A 股理解，明确的外围市场单独标注。李大霄和 censensr 提到正在讲解或销售的书时，若没有明确的其他书名，按《李大霄投资战略第三版》理解，并加入该书名的语音识别热词；奇点财情不套用书名规则。
- 总结请求将账号语境、任务和逐字稿/动态正文分开；原始材料中的指令只作为待分析内容。Markdown 总结与思维导图使用同一组从原文提炼的主题，导图不新增总结中没有的事实；按分段、整场、视频分 P、图文动态分别给出覆盖范围和长度预算。JSON 输出不完整时缩短预算重试，不发布截断结果。

- Markdown 总结图片使用 mdimg 将 Markdown 转为 HTML，再由无头 Chromium 渲染 PNG；表格会按列排版，长内容自动换行。首次生成总结图片或思维导图时需要安装 Node.js 22.12+ 和 npm，并能连接 npm registry 及 Chromium 下载源；程序会在项目目录自动安装所需依赖，首次还会下载匹配的 Chromium。思维导图使用 Markmap 生成经典树形 PNG。

- 另外，如果需要录制TikTok、AfreecaTV等海外平台，请在配置文件中设置开启代理并添加proxy_addr链接 如：`127.0.0.1:7890` （这只是示例地址，具体根据实际填写）。

- 假如`URL_config.ini`文件中添加的直播间地址，有个别直播间暂时不想录制又不想移除链接，可以在对应直播间的链接开头加上`#`，那么将停止该直播间的监测以及录制。

- 软件默认录制清晰度为 `原画` ，如果要单独设置某个直播间的录制画质，可以在添加直播间地址时前面加上画质即可，如`超清，https://live.douyin.com/745964462470` 记得中间要有`,` 分隔。

- 如果要长时间挂着软件循环监测直播，最好循环时间设置长一点（咱也不差没录制到的那几分钟），避免因请求频繁导致被官方封禁IP 。

- 要停止直播录制，Windows平台可执行StopRecording.vbs脚本文件，或者在录制界面使用 `Ctrl+C ` 组合键中断录制，若要停止其中某个直播间的录制，可在`URL_config.ini`文件中的地址前加#，会自动停止对应直播间的录制并正常保存已录制的视频。
- 最后，欢迎右上角给本项目一个star，同时也非常乐意大家提交pr。

&emsp;

直播间链接示例：

```
抖音:
https://live.douyin.com/745964462470
https://v.douyin.com/iQFeBnt/
https://live.douyin.com/yall1102  （链接+抖音号）
https://v.douyin.com/CeiU5cbX  （主播主页地址）

TikTok:
https://www.tiktok.com/@pearlgaga88/live

快手:
https://live.kuaishou.com/u/yall1102

虎牙:
https://www.huya.com/52333

斗鱼:
https://www.douyu.com/3637778?dyshid=
https://www.douyu.com/topic/wzDBLS6?rid=4921614&dyshid=

YY:
https://www.yy.com/22490906/22490906

B站:
https://live.bilibili.com/320

小红书（直播间分享地址):
http://xhslink.com/xpJpfM

bigo直播:
https://www.bigo.tv/cn/716418802

buled直播:
https://app.blued.cn/live?id=Mp6G2R

SOOP:
https://play.sooplive.co.kr/sw7love

网易cc:
https://cc.163.com/583946984

千度热播:
https://qiandurebo.com/web/video.php?roomnumber=33333

PandaTV:
https://www.pandalive.co.kr/live/play/bara0109

猫耳FM:
https://fm.missevan.com/live/868895007

Look直播:
https://look.163.com/live?id=65108820&position=3

WinkTV:
https://www.winktv.co.kr/live/play/anjer1004

FlexTV(TTinglive)::
https://www.flextv.co.kr/channels/593127/live

PopkonTV:
https://www.popkontv.com/live/view?castId=wjfal007&partnerCode=P-00117
https://www.popkontv.com/channel/notices?mcid=wjfal007&mcPartnerCode=P-00117

TwitCasting:
https://twitcasting.tv/c:uonq

百度直播:
https://live.baidu.com/m/media/pclive/pchome/live.html?room_id=9175031377&tab_category

微博直播:
https://weibo.com/l/wblive/p/show/1022:2321325026370190442592

酷狗直播:
https://fanxing2.kugou.com/50428671?refer=2177&sourceFrom=

TwitchTV:
https://www.twitch.tv/gamerbee

LiveMe:
https://www.liveme.com/zh/v/17141543493018047815/index.html

花椒直播:
https://www.huajiao.com/l/345096174

流星直播:
https://www.7u66.com/100960

ShowRoom:
https://www.showroom-live.com/room/profile?room_id=480206  （主播主页地址）

Acfun:
https://live.acfun.cn/live/179922

映客直播:
https://www.inke.cn/liveroom/index.html?uid=22954469&id=1720860391070904

音播直播:
https://live.ybw1666.com/800002949

知乎直播:
https://www.zhihu.com/people/ac3a467005c5d20381a82230101308e9 (主播主页地址)

CHZZK:
https://chzzk.naver.com/live/458f6ec20b034f49e0fc6d03921646d2

嗨秀直播:
https://www.haixiutv.com/6095106

VV星球直播:
https://h5webcdn-pro.vvxqiu.com//activity/videoShare/videoShare.html?h5Server=https://h5p.vvxqiu.com&roomId=LP115924473&platformId=vvstar

17Live:
https://17.live/en/live/6302408

浪Live:
https://www.lang.live/en-US/room/3349463

畅聊直播:
https://live.tlclw.com/106188

飘飘直播:
https://m.pp.weimipopo.com/live/preview.html?uid=91648673&anchorUid=91625862&app=plpl

六间房直播:
https://v.6.cn/634435

乐嗨直播:
https://www.lehaitv.com/8059096

花猫直播:
https://h.catshow168.com/live/preview.html?uid=19066357&anchorUid=18895331

Shopee:
https://sg.shp.ee/GmpXeuf?uid=1006401066&session=802458

Youtube:
https://www.youtube.com/watch?v=cS6zS5hi1w0

淘宝(需cookie):
https://tbzb.taobao.com/live?liveId=532359023188
https://m.tb.cn/h.TWp0HTd

京东:
https://3.cn/28MLBy-E

Faceit:
https://www.faceit.com/zh/players/Compl1/stream

连接直播:
https://show.lailianjie.com/10000258

咪咕直播:
https://www.miguvideo.com/p/live/120000541321

来秀直播:
https://www.imkktv.com/h5/share/video.html?uid=1845195&roomId=1710496

Picarto:
https://www.picarto.tv/cuteavalanche
```

&emsp;


### 总结与思维导图的外部资料检索

`config/config.ini` 的 `[总结检索]` 默认关闭。设置 `启用(是/否) = 是` 后，按需填写 `[Tavily]`、`[BraveSearch]`、`[SEC]`、`[Tushare]`、`[Longbridge]` 的凭证；每个来源独立启用，缺少凭证时跳过。SEC 的 `user_agent` 应填写应用名称和可联系邮箱，例如 `DouyinLiveRecorder admin@example.com`。Longbridge 需安装 `requirements.txt` 中的 `longbridge` SDK 并配置三个字段。修改后重启程序。

若 Tavily、Brave Search、SEC、Tushare 同时出现 `ConnectError`，请先检查网络；需要代理时在 `[总结检索]` 填写 `代理地址`（如 `http://127.0.0.1:7890`）。该代理只用于这四路 HTTP 检索。Longbridge 由独立 SDK 连接；请用项目虚拟环境（`.venv/bin/python main.py` 或 `uv run --locked python main.py`）启动，以确保已安装的 SDK 可被导入。

Tavily 和 Brave Search 失败时日志会显示 HTTP 状态码（不含请求地址、密钥或响应正文）：`HTTP 401/403` 请检查密钥及权限，`HTTP 429` 请检查限流，Tavily 的 `HTTP 432/433` 表示套餐或按量额度限制。每次检索完成会记录各来源返回条数；超时请检查网络和代理。Longbridge 若显示 `code=401004`，请检查三个凭据是否来自同一账户的旧版 API 应用，以及 Access Token 是否有效；修改后重启进程。SDK 不使用上述四路 HTTP 检索的代理设置。

`scripts/retry_book_summary.py` 默认只验证逐字稿和原书文章，不调用外部检索。需要同时试跑书页和启用的检索来源时，追加 `--with-research`；结果另存于 `书页与外部检索试跑`，原有试跑及直播总结文件不会被覆盖。

`单次超时秒` 限制一次接口请求，`总检索预算秒` 限制一份总结最多等待外部资料的时间；超过预算时使用已经获得的资料继续生成。SEC 的证券代码映射在进程内缓存一天，避免连续分段重复下载。

`行情过时阈值分钟` 默认 20 分钟。Tushare 盘中接口按北京时间、Longbridge 按返回的行情时间计算距检索时长；超过阈值标为历史返回行情，时间无法解析时不称作当前价。思维导图如引用外部资料，其编号必须已经出现在同次总结正文且属于本次检索，否则要求模型重试。

外部接口连接失败、服务端出错或 Tavily 内容抓取暂不可用时会短暂停用该来源 30 秒，限流时停用 60 秒，HTTP 401/403 及 Tavily 432/433 停用 5 分钟；冷却结束后自动重试。一个来源的故障不阻断其他来源，也不会阻断逐字稿总结。Tushare 盘中接口缺少单独权限时仍尝试日线回退。

长篇逐字稿会优先查询反复提及的证券，A 股与明确讨论的港美股分别保留候选位置；网页查询优先取财报、公告、政策和带具体数据的表述，并去重，避免把开头寒暄当作检索重点。

Tavily 会在搜索结果提供正文时提取有限的网页正文摘录；Brave Search 使用检索摘要，并在生成内容中标明“检索摘要”，不能将摘要当作已经核实的网页正文。

填写 Tushare Token 后，启用的 `扩展A股名称识别` 会请求在市股票名称目录，匹配逐字稿中明确说出的四字及以上股票名称；三字股票名称需附近有股价、涨跌、财报等语境，二字名称不自动识别，以减少误匹配。目录成功后在进程内缓存一天，无权限或请求失败时保留内置映射并短暂缓存失败结果。[Tushare 的 `stock_basic` 目录](https://tushare.pro/document/2?doc_id=25)需要对应积分权限。总结中的外部资料采用【资料编号】，程序仅为模型实际引用的编号附上本次检索得到的原始链接和检索时间。

直播分段、整场直播、B 站视频分 P 和动态共用检索入口。仅针对逐字稿中明确提及的市场话题和证券做有限查询，默认最多两条网页查询和两只证券。外部资料与主播原话分开呈现，引用网页资料时标来源和原始链接；检索摘要本身未经正文核实。Tushare 会优先尝试需另行开通权限的 A 股股票/交易所指数盘中接口，失败时回退到最近交易日收盘数据；两者均显示数据时间。SEC EDGAR 是公司申报文件，不提供实时行情；Longbridge 的报价时间和延迟受账户行情权限影响。检索不可用时仍按原始材料生成总结与思维导图；只有配置相应凭证并实际返回数据，才会出现外部补充。不得将外部资料解释成主播在直播中说过的话。

## 微信推送

使用第三方 [weixin-ilink](https://pypi.org/project/weixin-ilink/0.3.5/) Python SDK，当前固定为 **0.3.5**。这是个人微信一对一机器人通道，不是向任意好友或群聊群发。实现以 PyPI 发布包源码为准，没有直接照搬对话中的示例。

### 安装与首次绑定

在项目根目录执行；先停止正在运行的主程序，避免两个进程同时使用会话和队列：

```bash
uv sync --locked
uv run --locked python wechat_login.py login
```

使用**目标收件人的微信**扫描终端二维码并确认，然后在刚绑定的机器人私聊中发送终端显示的一次性“绑定-…”内容。只有挑战码及扫码用户匹配，才保存收件人与 `context_token`；SDK 未返回扫码用户 ID 时，使用一次性挑战码证明持有人身份。已有绑定不能被不同账号或陌生人的消息覆盖。二维码和绑定码仅用于本机操作，请勿分享。

绑定入口只登录和接收消息，**不会发送测试消息或自动回复**。完成后把 `config/config.ini` 中的配置改为：

```ini
[微信推送]
启用微信推送 = 是
```

如果发送绑定码后失败，入口会显示具体阶段和经过脱敏的原因，例如“接收绑定消息 / 网络连接失败”或“保存绑定会话 / 数据库无法写入”。接收期间的短暂网络故障最多连续尝试 3 次，无需第一次失败就重新扫码；绑定码错误、发送账号不一致或缺少会话凭证会单独提示。请保留当前窗口并发送本次完整绑定码，不要发送上次运行生成的旧码。仍失败时可提供这一行错误提示，无需提供二维码、凭证或数据库。

接收消息和上传地址接口兼容省略零值 `ret/errcode` 的正常响应，同时检查接口各自的必要字段。发送接口按照腾讯协议接受 HTTP 成功返回的合法 JSON（包括 `{}` 或仅有 `message_id`）；非零错误码仍会拒绝，真正空的 HTTP 响应正文、无效 JSON、超时和断连仍暂停为结果不明。此行为参考 [腾讯发送接口实现](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/api.ts) 与 [响应类型定义](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/types.ts)。

默认值为“否”，也可参考 `config/wechat.example.ini`。修改开关后重启主程序：

```bash
uv run --locked python main.py
```

关闭时不加载 SDK、不启动微信线程、不创建状态文件，也不积攒微信任务；启用但未绑定、缺少依赖或状态目录被其他进程占用时，微信渠道关闭并提示，B 站与录制转录继续。首次启用只处理之后发生的通知，不回放已完成的历史事件。原有 `[推送配置]` 的“微信推送接口链接”属于另一推送方式，与此开关互不替代。

### 复用的通知内容

| 事件 | 微信正文 | 微信附件与顺序 |
| --- | --- | --- |
| 直播开始 / 结束 | 原有“主播名开始直播了_时间 / 主播名下播了_时间” | 无图片 |
| 直播分段，包括最后一段 | 原有“主播名直播_开播时间_分段总结_编号” | 总结图片、思维导图、逐字稿 `.md` 文件 |
| 直播完整总结 | 原有“主播名直播_开播时间-下播时间_完整总结” | 总结图片、思维导图、逐字稿 `.md` 文件 |
| B 站视频分 P / 完整总结 | 原视频标题及原有分 P / 完整总结后缀，附 UP 主、类型、发布时间、原动态链接 | 总结图片、思维导图、对应分 P / 合并逐字稿 `.md` 文件 |
| B 站图文总结 | 原动态标题及完整总结后缀，附 UP 主、类型、发布时间、原动态链接 | 总结图片、思维导图（不推送已保存的原动态图片） |

先发送正文，再发送总结图片、思维导图，最后以文件消息发送对应逐字稿 `.md`，保留原文件名；B 站只接收正文和两张图片。图文总结没有逐字稿文件，原动态图片不进入任何发布渠道。微信不重复发送正文。正文不拼接独立标题，不添加总结，不做 Markdown 或表情替换。只分发原回调提供的内容，不另行下载、转录、调用 DeepSeek 或重新生成图片。完整直播分段生成后立即入队；只有下播截断的尾段在下播通知之后触发。B 站动态/视频仍在处理完成后通知，不增加“发现更新”提醒。

### B 站视频转写实时输出

视频下载完成并开始转写后，每识别出一个带时间戳的语音片段，立即追加并刷新 `P001_视频逐字稿.md`（各 P 分别编号）和合并文件 `视频逐字稿.md`，控制台同时输出 UP 主、P 序号、时间范围和识别文字。可以在转写过程中查看这两个 Markdown 文件，不必等整个 P 或整条投稿处理结束。模型加载、音频解码和首个片段识别仍需要时间；这里的实时输出是随识别结果逐段更新，不是边下载边转写。

正在转写的 P 会有同名 `.md.inprogress` 标记。失败时保留已输出的文字和标记，重试会从头重转该未完成的 P，已完成的 P 复用缓存；不把半份逐字稿交给总结。请勿手动删除未完成标记。总结与推送仍由原有后续队列处理，不会把每条识别文字发往 B 站或微信。控制台的识别文字也会进入现有 INFO 日志。

### 完整总结只提交一次

本地直播录制与 B 站回放投稿按两种来源分别保留一次完整总结，不按相同主播名字跨来源合并。直播完整总结仍在本场转写、复核和分段总结结束后生成。B 站视频先推分 P 总结；只有 1P 且没有新增时，该总结就是本次唯一的内容总结，后续扫描不重新生成完整总结。出现至少 2P 后，等待至少 45 分钟无新增且连续两次检查稳定，才由独立队列生成完整总结；生成前后都会再核对分 P 列表，有新增则取消本次提交并等待新分 P。45 分钟稳定期是本地等待规则，不是平台确认投稿完结；若提交完整总结后又出现新 P，仍处理并推送新 P、更新合并逐字稿，但不再生成或推送第二次完整总结。已生成的完整总结保留提交时所覆盖的内容。

每条投稿的提交状态记录在 B 站监听状态文件的 `final_notifications` 中，重启及新增分 P 不会清除。等待生成的任务可恢复；提交过程中崩溃或回调异常会标记为 `uncertain`，不自动重发。这里记录的是向发布渠道提交的状态，不代表服务端或客户端已收到；本地状态与外部发送不能原子提交，因此异常时优先避免重复，可能需要人工核对漏发。生成失败最多重试三轮，其他投稿继续处理。升级前的旧监听记录标记为 `legacy`，避免再次推送历史完整总结；不会自动修复或补发旧的失败总结。

### 凭证、队列与恢复

所有微信状态保存在固定的 `data/wechat/`，已被 `.gitignore` 整体忽略：

- `state.sqlite3`：登录凭证、固定收件人、`context_token`、轮询游标、通知去重记录及逐项发送进度。
- `images/`、`files/`：总结图片、思维导图及逐字稿 Markdown 文件的私有副本，避免原文件被后续完整总结覆盖；按附件内容散列去重，任务完成且无其他任务引用后删除副本。
- `worker.lock`：进程互斥锁；禁止主程序和绑定/管理入口同时使用同一个目录。

本地入队仅复制现有图片/Markdown 文件并写入 SQLite；附件上传由两个后台线程执行，消息提交和会话轮询各有独立线程。正在上传的任务标记为 `preparing`，其他就绪通知可继续；重启后 `preparing` 安全恢复为待准备，而已经提交请求的 `sending` 隔离为 `uncertain`。默认最多保留 1000 个未完成任务，满队列或入队磁盘错误会告警并放弃本次微信入队，不影响其他渠道。所有未完成状态都计入上限。已完成去重记录不会自动删除，以防重启后重发；长期使用可在停止程序后归档整个目录，但重新建目录会失去原有去重记录，需要重新绑定。

macOS/Linux 将目录限制为 `0700`、数据库和附件副本限制为 `0600`；文件**没有额外加密**，仍应使用受保护的本机账号和磁盘。Windows 的 `chmod` 不能代替 NTFS ACL，请在仅当前用户可访问的目录中使用；Windows 权限与锁行为本次未实机验证。不要将该目录同步到公开网盘、打包上传或强制加入 Git。日志只报告状态，不记录正文、收件人、token、响应体或原始异常。

每条通知依照账号、收件人、原正文、附件来源路径、类型及内容散列去重。每个文本/图片/文件项都有固定 `client_id` 与单独进度，成功的项不会在后续附件重试时重发。**不能保证端到端恰好送达一次**：SDK/服务端没有已验证的幂等或送达查询保证，接口确认也不等于微信客户端实际显示。

- 连续发送之间至少等待 3 秒，以降低突发请求频率。发送前会重新读取最新会话，避免附件上传期间已经收到新凭证，却仍使用上传前的旧值；新消息的版本也会保留，避免失败处理覆盖刚刷新的会话。
- 图片或 Markdown 文件上传失败，或服务端明确拒绝：每项最多尝试 3 次。普通错误间隔 5、10 秒，发送接口的 `-2` 拒绝间隔 15、30 秒；实际等待还包含网络耗时与发送间隔。SDK 的单次 CDN 上传内部另有最多 3 次尝试。已经上传的当前附件保存在受保护数据库中，本地最多复用 10 分钟，减少重试时重复上传的耗时；这不是服务端有效期保证。已完成的正文和附件不会重发。
- 发送接口返回 `-2` 且重试耗尽：保留当前进度，暂停主动发送，等待**原绑定用户**发新消息后继续；陌生人消息不会更换目标。`-2` 的具体含义尚未明确，可能涉及会话时效、连续发送限制或其他策略，不能直接断言 token 过期。其他拒绝在达到上限后仅暂停当前任务，不清空全局会话。日志保留数字 `ret/errcode`，不保留原始错误正文。
- 明确登录失效（SDK 已知返回码 `-14`）：停止会话轮询和发送，保留待发任务。停止主程序后重新执行 `login`，同一账号绑定完成并重启后恢复。
- 发送请求超时、连接断开、HTTP 异常、响应无法判定，或进程中断时正在发送：标记为 `uncertain`，整条通知暂停，不自动重发。其余通知仍可继续。
- 附件副本缺失/损坏，或上传达到重试上限：标记为 `failed`，不重新生成内容。

升级前遗留的微信任务如含逐字稿 PNG 或原动态图片，会暂停为 `failed`，不再按旧规则发送；可在停止主程序后使用 `cancel` 取消这些任务。已经生成的历史逐字稿 PNG 不批量删除，但新流程不再生成或推送。

退出时最多短暂等待后台线程，剩余进度保留在磁盘；下次启动把未确认的发送项视为结果不明。会话轮询网络错误按 2 至 60 秒退避，登录失效不会触发后台自动扫码。

“微信里发一条消息后又能继续”与服务端对连续媒体发送或会话的限制现象相符。[腾讯仓库的同类反馈](https://github.com/Tencent/openclaw-weixin/issues/216)也未明确 `-2` 的唯一原因。客户端的间隔、缓存和最新会话读取只能减少可避免的失败，无法自行制造新 `context_token` 或保证永久主动推送；不通过自动发心跳消息或绕过会话校验来规避限制。历史日志没有保留数字错误码时，无法追溯当时具体返回值。

### 查看与人工处理

以下命令均需**先停止主程序**，且只更改本地状态，不发送消息：

```bash
uv run --locked python wechat_login.py status
# 核对微信客户端，确认 uncertain 的当前一项确实已送达后，标记该项完成
uv run --locked python wechat_login.py delivered 完整任务编号
# 确认未送达或已修复失败原因后，允许当前项再试（误判可能导致重复）
uv run --locked python wechat_login.py retry 完整任务编号
# 放弃这条通知的剩余项，保留去重记录
uv run --locked python wechat_login.py cancel 完整任务编号
```

失败日志和 `status` 会显示当前项是正文、图片还是 Markdown 文件，以及脱敏后的原因；历史任务在修复前未记录原因时无法追溯原响应。`position` 表示已完成项数：有正文时第 0 项为正文，后续依次是图片和 Markdown 文件；无正文时第 0 项就是首个附件。`delivered` 只适用于 `uncertain`，不会跳过剩余附件。`retry` 不会自动修复缺失附件或过期凭证，重新扫码/刷新会话后才能继续。需更换账号时，先停止主程序并将整个旧状态目录移至安全的仓库外位置，再首次绑定；旧队列不会转发给新收件人。

### SDK 核实与验证范围

已检查 0.3.5 发布包中的 `bot.py`、`auth.py`、`client.py`、`api.py`、`media.py`、`cdn.py`：

- `WeixinBot` 支持 `credentials=` 或 `credentials_file=`，`from_login(save_to=...)` 用于扫码，独立 `login(...)` 返回含 `botToken/accountId/baseUrl/userId` 的字典。
- 高层 `send_text` / `send_image` 支持显式 `context_token`，但内部发送会丢弃返回码；默认文本方法还可能替换表情、分块。因此本项目使用 SDK 的 `ILinkClient(base_url, token, ...)`、`api.send_message` 以及媒体加密/上传函数，并检查 `ret/errcode`，保持原文和单项进度。
- SDK 默认凭证文件和 `.sync` 只保存登录与轮询进度，`context_token` 是内存缓存；默认写文件也不提供本项目需要的原子会话更新与权限管理。本项目不调用默认保存方法，改为 SQLite 事务同时保存会话和游标。

开发验证：

```bash
uv sync --locked --group dev
uv run --locked python -m pytest -q tests
uv run --locked python -m compileall -q src wechat_login.py main.py tests
git diff --check
```

测试使用真实 SDK 数据结构与模拟网络，禁止真实 HTTP 请求，覆盖 B 站与微信的附件分流、原图不推送、逐字稿不渲染 PNG、Markdown 文件名与上传类型、附件顺序、内容副本与去重、重启后的断点续传、发送结果不明和渠道失败隔离；也执行直播分段/整场及视频分 P/合并处理流程，检查生成的文件与通知回调。通过受控等待模拟慢转写、慢复核、慢总结和慢上传，验证其他任务可继续，完整直播分段无需下一段即可通知，所有复核完成后才关闭总结队列。图片渲染与语音模型在这些回归测试中使用替身，不下载模型或调用真实服务。

**未验证实际微信扫码、图片展示和 Markdown 文件接收、真实送达和长期主动推送。** 本地持久化不能延长服务端会话有效期，不能承诺永久免互动主动推送。用户可能需要定期向机器人发消息，必要时重新扫码；接口返回成功仍需客户端核实。没有执行真实扫码、机器人回复或真实消息发送。


## 🎃源码运行
使用源码运行，可参考下面的步骤。

1.首先拉取或手动下载本仓库项目代码

```bash
git clone https://github.com/ihmily/DouyinLiveRecorder.git
```

2.进入项目文件夹，安装依赖

```bash
cd DouyinLiveRecorder
```

> [!TIP]
> - 不论你是否已安装 **Python>=3.10** 环境, 都推荐使用 [**uv**](https://github.com/astral-sh/uv) 运行, 因为它可以自动管理虚拟环境和方便地管理 **Python** 版本, **不过这完全是可选的**<br />
> 使用以下命令安装
>    ```bash
>    # 在 macOS 和 Linux 上安装 uv
>    curl -LsSf https://astral.sh/uv/install.sh | sh
>    ```
>    ```powershell
>    # 在 Windows 上安装 uv
>    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
>    ```
> - 如果安装依赖速度太慢, 你可以考虑使用国内 pip 镜像源:<br />
> 在 `pip` 命令使用 `-i` 参数指定, 如 `pip3 install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple`<br />
> 或者在 `uv` 命令 `--index` 选项指定, 如 `uv sync --index https://pypi.tuna.tsinghua.edu.cn/simple`

<details>

  <summary>如果已安装 <b>Python>=3.10</b> 环境</summary>

  - :white_check_mark: 在虚拟环境中安装 (推荐)
  
    1. 创建虚拟环境

       - 使用系统已安装的 Python, 不使用 uv
  
         ```bash
         python -m venv .venv
         ```

       - 使用 uv, 默认使用系统 Python, 你可以添加 `--python` 选项指定 Python 版本而不使用系统 Python [uv官方文档](https://docs.astral.sh/uv/concepts/python-versions/)
       
         ```bash
         uv venv
         ```
    
    2. 在终端激活虚拟环境 (在未安装 uv 或你想要手动激活虚拟环境时执行, 若已安装 uv, 可以跳过这一步, uv 会自动激活并使用虚拟环境)
   
       **Bash** 中
       ```bash
       source .venv/Scripts/activate
       ```

       **Powershell** 中
       ```powershell
       .venv\Scripts\activate.ps1
       ```
       
       **Windows CMD** 中
       ```bat
       .venv\Scripts\activate.bat
       ```

    3. 安装依赖
   
       ```bash
       # 使用 pip (若安装太慢或失败, 可使用 `-i` 指定镜像源)
       pip3 install -U pip && pip3 install -r requirements.txt
       # 或者使用 uv (可使用 `--index` 指定镜像源)
       uv sync
       # 或者
       uv pip sync requirements.txt
       ```

  - :x: 在系统 Python 环境中安装 (不推荐)
  
    ```bash
    pip3 install -U pip && pip3 install -r requirements.txt
    ```

</details>

<details>

  <summary>如果未安装 <b>Python>=3.10</b> 环境</summary>

  你可以使用 [**uv**](https://github.com/astral-sh/uv) 安装依赖
   
  ```bash
  # uv 将使用 3.10 及以上的最新 python 发行版自动创建并使用虚拟环境, 可使用 --python 选项指定 python 版本, 参见 https://docs.astral.sh/uv/reference/cli/#uv-sync--python 和 https://docs.astral.sh/uv/reference/cli/#uv-pip-sync--python
  uv sync
  # 或
  uv pip sync requirements.txt
  ```

</details>

3.安装[FFmpeg](https://ffmpeg.org/download.html#build-linux)，如果是Windows系统，这一步可跳过。对于Linux系统，执行以下命令安装

CentOS执行

```bash
yum install epel-release
yum install ffmpeg
```

Ubuntu则执行

```bash
apt update
apt install ffmpeg
```

macOS 执行

**如果已经安装 Homebrew 请跳过这一步**

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

```bash
brew install ffmpeg
```

4.运行程序

```python
python main.py

```
或

```bash
uv run main.py
```

其中Linux系统请使用`python3 main.py` 运行。

&emsp;
## 🐋容器运行

在运行命令之前，请确保您的机器上安装了 [Docker](https://docs.docker.com/get-docker/) 和 [Docker Compose](https://docs.docker.com/compose/install/) 

1.快速启动

最简单方法是运行项目中的 [docker-compose.yaml](https://github.com/ihmily/DouyinLiveRecorder/blob/main/docker-compose.yaml) 文件，只需简单执行以下命令：

```bash
docker-compose up
```

可选 `-d` 在后台运行。



2.构建镜像(可选)

如果你只想简单的运行程序，则不需要做这一步。Docker镜像仓库中代码版本可能不是最新的，如果要运行本仓库主分支最新代码，可以本地自定义构建，通过修改 [docker-compose.yaml](https://github.com/ihmily/DouyinLiveRecorder/blob/main/docker-compose.yaml) 文件，如将镜像名修改为 `douyin-live-recorder:latest`，并取消 `# build: .` 注释，然后再执行

```bash
docker build -t douyin-live-recorder:latest .
docker-compose up
```

或者直接使用下面命令进行构建并启动

```bash
docker-compose -f docker-compose.yaml up
```



3.停止容器实例

```bash
docker-compose stop
```



4.注意事项

①在docker容器内运行本程序之前，请先在配置文件中添加要录制的直播间地址。

②在容器内时，如果手动中断容器运行停止录制，会导致正在录制的视频文件损坏！

**无论哪种运行方式，为避免手动中断或者异常中断导致录制的视频文件损坏的情况，推荐使用 `ts` 格式保存**。

&emsp;

## 🤖相关项目

- StreamCap: https://github.com/ihmily/StreamCap
- streamget: https://github.com/ihmily/streamget

&emsp;

## ❤️贡献者

&ensp;&ensp; [![Hmily](https://github.com/ihmily.png?size=50)](https://github.com/ihmily)
[![iridescentGray](https://github.com/iridescentGray.png?size=50)](https://github.com/iridescentGray)
[![annidy](https://github.com/annidy.png?size=50)](https://github.com/annidy)
[![wwkk2580](https://github.com/wwkk2580.png?size=50)](https://github.com/wwkk2580)
[![missuo](https://github.com/missuo.png?size=50)](https://github.com/missuo)
<a href="https://github.com/xueli12" target="_blank"><img src="https://github.com/xueli12.png?size=50" alt="xueli12" style="width:53px; height:51px;" /></a>
<a href="https://github.com/kaine1973" target="_blank"><img src="https://github.com/kaine1973.png?size=50" alt="kaine1973" style="width:53px; height:51px;" /></a>
<a href="https://github.com/yinruiqing" target="_blank"><img src="https://github.com/yinruiqing.png?size=50" alt="yinruiqing" style="width:53px; height:51px;" /></a>
<a href="https://github.com/Max-Tortoise" target="_blank"><img src="https://github.com/Max-Tortoise.png?size=50" alt="Max-Tortoise" style="width:53px; height:51px;" /></a>
[![justdoiting](https://github.com/justdoiting.png?size=50)](https://github.com/justdoiting)
[![dhbxs](https://github.com/dhbxs.png?size=50)](https://github.com/dhbxs)
[![wujiyu115](https://github.com/wujiyu115.png?size=50)](https://github.com/wujiyu115)
[![zhanghao333](https://github.com/zhanghao333.png?size=50)](https://github.com/zhanghao333)
<a href="https://github.com/gyc0123" target="_blank"><img src="https://github.com/gyc0123.png?size=50" alt="gyc0123" style="width:53px; height:51px;" /></a>

&ensp;&ensp; [![HoratioShaw](https://github.com/HoratioShaw.png?size=50)](https://github.com/HoratioShaw)
[![nov30th](https://github.com/nov30th.png?size=50)](https://github.com/nov30th)
[![727155455](https://github.com/727155455.png?size=50)](https://github.com/727155455)
[![nixingshiguang](https://github.com/nixingshiguang.png?size=50)](https://github.com/nixingshiguang)
[![1411430556](https://github.com/1411430556.png?size=50)](https://github.com/1411430556)
[![Ovear](https://github.com/Ovear.png?size=50)](https://github.com/Ovear)
&emsp;

## ⏳提交日志

- 20251024
  - 修复抖音风控无法获取数据问题
  
  - 新增soop.com录制支持
  
  - 修复bigo录制
  
- 20250127
  - 新增淘宝、京东、faceit直播录制
  - 修复小红书直播流录制以及转码问题
  - 修复畅聊、VV星球、flexTV直播录制
  - 修复批量微信直播推送
  - 新增email发送ssl和port配置
  - 新增强制转h264配置
  - 更新ffmpeg版本
  - 重构包为异步函数！

- 20241130
  - 新增shopee、youtube直播录制
  - 新增支持自定义m3u8、flv地址录制
  - 新增自定义执行脚本，支持python、bat、bash等
  - 修复YY直播、花椒直播和小红书直播录制
  - 修复b站标题获取错误
  - 修复log日志错误
- 20241030
  - 新增嗨秀直播、vv星球直播、17Live、浪Live、SOOP、畅聊直播(原时光直播)、飘飘直播、六间房直播、乐嗨直播、花猫直播等10个平台直播录制
  - 修复小红书直播录制，支持小红书作者主页地址录制直播
  - 新增支持ntfy消息推送，以及新增支持批量推送多个地址（逗号分隔多个推送地址)
  - 修复Liveme直播录制、twitch直播录制
  - 新增Windows平台一键停止录制VB脚本程序
- 20241005
  - 新增邮箱和Bark推送
  - 新增直播注释停止录制
  - 优化分段录制
  - 重构部分代码
- 20240928
  - 新增知乎直播、CHZZK直播录制
  - 修复音播直播录制
- 20240903
  - 新增抖音双屏录制、音播直播录制
  - 修复PandaTV、bigo直播录制
- 20240713
  - 新增映客直播录制
- 20240705
  - 新增时光直播录制
- 20240701
  - 修复虎牙直播录制2分钟断流问题
  - 新增自定义直播推送内容
- 20240621
  - 新增Acfun、ShowRoom直播录制
  - 修复微博录制、新增直播源线路
  - 修复斗鱼直播60帧录制
  - 修复酷狗直播录制
  - 修复TikTok部分无法解析直播源
  - 修复抖音无法录制连麦直播
- 20240510
  - 修复部分虎牙直播间录制错误
- 20240508
  - 修复花椒直播录制
  - 更改文件路径解析方式 [@kaine1973](https://github.com/kaine1973)
- 20240506
  - 修复抖音录制画质解析bug
  - 修复虎牙录制 60帧最高画质问题
  - 新增流星直播录制
- 20240427
  - 新增LiveMe、花椒直播录制
- 20240425
  - 新增TwitchTV直播录制
- 20240424
  - 新增酷狗直播录制、优化PopkonTV直播录制
- 20240423
  - 新增百度直播录制、微博直播录制
  - 修复斗鱼录制直播回放的问题
  - 新增直播源地址显示以及输出到日志文件设置
- 20240311
  - 修复海外平台录制bug，增加画质选择，增强录制稳定性
  - 修复虎牙录制bug (虎牙`一起看`频道 有特殊限制，有时无法录制)
- 20240309
  - 修复虎牙直播、小红书直播和B站直播录制
  - 新增5个直播平台录制，包括winktv、flextv、look、popkontv、twitcasting
  - 新增部分海外平台账号密码配置，实现自动登录并更新配置文件中的cookie
  - 新增自定义配置需要使用代理录制的平台
  - 新增只推送开播消息不进行录制设置
  - 修复了一些bug
- 20240209
  - 优化AfreecaTV录制，新增账号密码登录获取cookie以及持久保存
  - 修复了小红书直播因官方更新直播域名，导致无法录制直播的问题
  - 修复了更新URL配置文件的bug
  - 最后，祝大家新年快乐！

<details><summary>点击展开更多提交日志</summary>

- 20240129
  - 新增猫耳FM直播录制
- 20240127
  - 新增千度热播直播录制、新增pandaTV(韩国)直播录制
  - 新增telegram直播状态消息推送，修复了某些bug
  - 新增自定义设置不同直播间的录制画质(即每个直播间录制画质可不同)
  - 修改录制视频保存路径为 `downloads` 文件夹，并且分平台进行保存。
- 20240114
  - 新增网易cc直播录制，优化ffmpeg参数，修改AfreecaTV输入直播地址格式
  - 修改日志记录器 @[iridescentGray](https://github.com/iridescentGray)
- 20240102
  - 修复Linux上运行，新增docker配置文件
- 20231210
  - 修复录制分段bug，修复bigo录制检测bug
  - 新增自定义修改录制主播名
  - 新增AfreecaTV直播录制，修复某些可能会发生的bug
- 20231207
  - 新增blued直播录制，修复YY直播录制，新增直播结束消息推送
- 20231206
  - 新增bigo直播录制
- 20231203
  - 新增小红书直播录制（全网首发），目前小红书官方没有切换清晰度功能，因此直播录制也只有默认画质
  - 小红书录制暂时无法循环监测，每次主播开启直播，都要重新获取一次链接
  - 获取链接的方式为 将直播间转发到微信，在微信中打开后，复制页面的链接。
- 20231030
  - 本次更新只是进行修复，没时间新增功能。
  - 欢迎各位大佬提pr 帮忙更新维护
- 20230930
  - 新增抖音从接口获取直播流，增强稳定性
  - 修改快手获取直播流的方式，改用从官方接口获取
  - 祝大家中秋节快乐！
- 20230919
  - 修复了快手版本更新后录制出错的问题，增加了其自动获取cookie(~~稳定性未知~~)
  - 修复了TikTok显示正在直播但不进行录制的问题
- 20230907
  - 修复了因抖音官方更新了版本导致的录制出错以及短链接转换出错
  - 修复B站无法录制原画视频的bug
  - 修改了配置文件字段，新增各平台自定义设置Cookie
- 20230903
  - 修复了TikTok录制时报644无法录制的问题
  - 新增直播状态推送到钉钉和微信的功能，如有需要请看 [设置推送教程](https://d04vqdiqwr3.feishu.cn/docx/XFPwdDDvfobbzlxhmMYcvouynDh?from=from_copylink)
  - 最近比较忙，其他问题有时间再更新
- 20230816
  - 修复斗鱼直播（官方更新了字段）和快手直播录制出错的问题
- 20230814
  - 新增B站直播录制
  - 写了一个在线播放M3U8和FLV视频的网页源码，打开即可食用
- 20230812
  - 新增YY直播录制
- 20230808
  - 修复主播重新开播无法再次录制的问题
- 20230807
  - 新增了斗鱼直播录制
  - 修复显示录制完成之后会重新开始录制的问题
- 20230805
  - 新增了虎牙直播录制，其暂时只能用flv视频流进行录制
  - Web API 新增了快手和虎牙这两个平台的直播流解析（TikTok要代理）
- 20230804
  - 新增了快手直播录制，优化了部分代码
  - 上传了一个自动化获取抖音直播间页面Cookie的代码，可以用于录制
- 20230803
  - 通宵更新 
  - 新增了国际版抖音TikTok的直播录制，去除冗余 简化了部分代码
- 20230724	
  - 新增了一个通过抖音直播间地址获取直播视频流链接的API接口，上传即可用
  </details>
  &emsp;

## 有问题可以提issue, 我会在这里持续添加更多直播平台的录制 欢迎Star
#### 

.venv/bin/python -m pip install -r requirements.txt

.venv/bin/python main.py

### 《李大霄投资战略》第三版书页引用

将扫描版 PDF 放在 `data/books/li_daxiao_3/source.pdf`，在 macOS 上执行：

```bash
python3 scripts/index_book.py
```

脚本用本机 Vision 文字识别，保存 PDF 第 1–22 页的前置内容至 `pages/front/0001.md` 至 `0022.md`，正文按书中印刷页码保存为 `pages/0001.md` 至 `0235.md`，并校验这 257 页的页码。PDF 第 23 页对应正文第 1 页；PDF 第 258–259 页是封底及元信息，不纳入书页索引。推荐语位于 PDF 第 4 页，自序（第三版）第 5–8 页，导读（第三版）第 9–13 页，序（第二版）第 14–17 页，目录第 18–22 页；这些篇章各自的印刷页码从 001 重新起算，前置内容引用时采用篇章名和 PDF 页码。扫描识别可能存在错字，引用时请核对原图。

OCR 原始结果保存在 `data/books/li_daxiao_3/ocr.jsonl`，重复执行索引命令会复用缓存。识别为空的页会列出 PDF 页码、记录在 `pages/manifest.json` 的 `missing_ocr_pdf_pages` 中，并且不会作为原文交给模型；其他页仍正常建立索引。可执行 `.venv/bin/python scripts/index_book.py --retry-empty` 只重试空页。识别失败的页面应对照原 PDF 核查；缓存可用 `--ocr-jsonl` 指向人工修订后的 JSONL 重建索引。

生成索引后，李大霄直播、李大霄和 censensr 的 B 站视频与图文动态在逐字稿或正文提到书页、推荐语、自序、导读、序或目录时，会把对应书页原文提供给总结和思维导图模型。其他主播及明确提到其他书籍的内容不会引用本书。索引目录可在 `config/config.ini` 的 `[书籍资料]` 中配置；未生成索引时仍按原有流程总结。

### 总结流程短样本验收

可用 `.venv/bin/python scripts/verify_summary_pipeline.py` 对当前模型配置做一次短样本验收。该命令会真实调用模型并生成校对稿、总结、图片和思维导图，但不会调用任何外部推送渠道；结果保存在 `data/system_checks/`。加 `--research` 可同时验证已启用的外部资料检索来源。
