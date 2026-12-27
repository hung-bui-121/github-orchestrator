# Thiết kế github-orchestrator

Trạng thái: **đã duyệt** (2026-12-23), bản 0.1 đến 0.6 đã xong, đang làm bản 0.7. Chi tiết kỹ thuật: `docs/architecture.md`.

Plugin Claude Code quản lý issue và source code trên GitHub, đồng thời điều phối các worker làm issue. Lấy cảm hứng
từ `mps-git-flow` (GitLab + Jira).

## 1. Quyết định đã chốt

| # | Quyết định |
|---|---|
| 1 | Người dùng gồm cả người không rành git: nói tiếng Việt đơn giản, tự cài công cụ thiếu, chấp nhận thêm bước kiểm tra. |
| 2 | Phiên chính chỉ quản lý và điều phối. Code do worker (subagent) viết. |
| 3 | Mọi thay đổi phải gắn với issue; mặc định miễn cho `chore` và `docs`. |
| 4 | Quản lý bằng label + milestone. Chưa dùng GitHub Projects. |
| 5 | Được dùng lại code của `mps-git-flow` khi hợp lý. |
| 6 | Có setting bỏ qua PR, đưa nhánh đang làm thẳng vào `main`. |
| 7 | Merge thẳng dùng squash: mỗi issue là một commit duy nhất trên `main`. |
| 8 | Issue do worker làm được tự merge khi review và kiểm tra đều đạt. |
| 9 | Luôn rebase nhánh làm việc lên source mới nhất trước khi commit và trước khi vào `main`. Được force push nhánh làm việc khi cần. |
| 10 | Câu hỏi cho người dùng hiện trên một trang HTML local có badge số, trả lời ngay tại đó. |
| 11 | Repo plugin là public. Đăng nhập GitHub trên máy là để làm việc với repo của dự án. |
| 12 | Commit message có id issue: `feat: #12 {message}`, `fix: #12 {message}`...; không có chữ ký agent. |
| 13 | Dùng `gh`, mỗi repo gắn cố định một account GitHub. PAT chỉ là đường dự phòng qua biến `GH_TOKEN`. |
| 14 | QC báo lỗi kèm ảnh, video qua form trên trang câu hỏi. QC có quyền ghi vào repo. |
| 15 | Bug có mức độ nghiêm trọng: `severity:critical`, `severity:major`, `severity:minor`. |
| 16 | Bug sửa xong chờ QC kiểm tra lại: đạt thì gỡ `status:needs-verify`, chưa đạt thì mở lại kèm bằng chứng mới. |
| 17 | QC giao được bug cho một người cụ thể trong team ngay khi báo lỗi. |
| 18 | Mở Claude Code ở thư mục trống thì plugin hỏi repo nào và tải bản đầy đủ hay bản lite. Repo được nêu bằng cách dán `owner/repo` hoặc bất kỳ địa chỉ github.com nào của nó; không có danh sách để chọn. Thư mục có file mà chưa có git: không tải vào đó, người dùng mở Claude Code ở một thư mục trống. |
| 19 | Bản lite không có source: làm được mọi việc về issue (báo lỗi kèm ảnh, giao người, tìm trùng, kiểm tra lại, bình luận, phân loại, đóng); việc về code bị plugin từ chối. Chuyển sang bản đầy đủ tại chỗ được; không có chiều ngược lại. |
| 20 | Bản lite là một thư mục git rỗng, không chứa file nào của dự án. Ở đó plugin không đọc repo bằng git: cấu hình và mẫu issue lấy thẳng từ GitHub bằng account của repo. |
| 21 | Câu hỏi "repo nào, lite hay đầy đủ" được hỏi trong chat, vì chưa có dự án thì chưa có trang. Đây là ngoại lệ của quyết định 10. |

## 2. Vai trò

| Vai trò | Làm | Không làm |
|---|---|---|
| **Điều phối** (phiên chính, theo skill) | Hỏi người dùng qua trang câu hỏi, chọn issue, giao việc, gọi reviewer, commit, push, tạo PR hoặc merge | Viết code của issue |
| **Worker** (subagent, worktree riêng) | Đọc issue, viết code, chạy kiểm tra, báo kết quả | Commit, push, sửa issue, tự duyệt code của mình |
| **Reviewer phạm vi / Reviewer code** (subagent chỉ đọc) | Đánh giá thay đổi | Sửa file |
| **Script `orc.py`** | Giữ luật, là đường duy nhất để thay đổi git và GitHub | Tự quyết định thay người dùng |

- Điều phối là skill ở phiên chính, không phải subagent, vì cần hỏi và nhận xác nhận của người dùng.
- Worker không commit, nên mọi thay đổi đều đi qua đúng một cổng review.
- Giới hạn của worker là chỉ dẫn cộng với kiểm tra của script, không phải sandbox. Trước khi review, script kiểm tra
  HEAD của worktree còn đúng như lúc giao; nếu worker đã tự commit thì dừng.

## 3. Skill

| Skill | Khi nào dùng | Ở bản lite (mục 17) |
|---|---|---|
| `setup` | Lần đầu trong một repo: kiểm tra quyền, tạo cấu hình, label, issue template, file rule | Không chạy. Nói: cài đặt dự án cần bản đầy đủ; nhờ lead chạy cài đặt từ một bản đầy đủ, hoặc nói "chuyển sang bản đầy đủ" |
| `issue` | Tạo (có tìm trùng), xem, phân loại, chia thành issue con, đặt quan hệ chặn | Như thường, trừ việc xem code để làm rõ issue: nói rõ bản lite không có source. Không giao worker |
| `bug` (0.2) | QC báo lỗi kèm ảnh, video (mục 13) | Như thường, cả báo lỗi lẫn kiểm tra lại |
| `start` | Người dùng tự làm một issue: tạo nhánh từ issue | Không chạy. Nói câu từ chối của bản lite (17.4) |
| `submit` | Đưa thay đổi lên: review, xác nhận, commit, rồi PR hoặc merge thẳng | Không chạy. Nói câu từ chối của bản lite |
| `dispatch` | Giao một hoặc nhiều issue cho worker, theo dõi, rồi đưa từng kết quả qua `submit` | Không chạy. Nói câu từ chối của bản lite |
| `orchestrate` (0.6) | Cửa sổ này thành điều phối: mở trang câu hỏi, bật đội worker, làm tiếp việc dở, giao các issue sẵn sàng; dừng, bật lại, gỡ worker (mục 16) | Mở trang và chờ phiếu báo lỗi, không bật worker. Dự án có bật kiểm tra lại bug thì liệt kê luôn bug đang chờ |
| `worker` (0.6) | Cửa sổ do người dùng tự mở vào đội làm worker, hoặc rời đội (mục 16) | Không chạy. Nói câu từ chối của bản lite |

Từ bản 0.7, skill đầu tiên chạy trong phiên xem thư mục đang mở là gì trước khi làm việc khác (17.1). Riêng `worker` không làm bước này và không tải gì về:
cửa sổ worker phải được mở ở một working tree riêng của dự án.

Không làm lại việc theo dõi CI và comment của PR: Claude Code đã có `/steward`.

## 4. Luồng chính

```
issue (status:ready)
  -> dispatch: worker trong worktree      hoặc   start: người dùng tự làm
  -> cập nhật source mới nhất (mục 5.1)
  -> review phạm vi + review code (song song, cùng Bundle-ID) + chạy checks
  -> đạt hết: đi tiếp    chưa đạt: trả worker sửa, hoặc hỏi trên trang câu hỏi
  -> commit trên nhánh issue
  -> delivery.mode = "direct": cập nhật lần nữa, squash vào main, issue tự đóng
     delivery.mode = "pr":     cập nhật lần nữa, push nhánh, tạo PR có "Closes #12"
```

### 4.1 Dispatch

1. **Chọn issue:** có `status:ready`, đang mở, không bị issue đang mở khác chặn, chưa có người khác nhận.
2. **Lập kế hoạch:** issue có vẻ sửa cùng khu vực thì xếp nối tiếp. Đây chỉ là dự đoán; bước merge ở mục 5 mới là chốt
   chặn thật. Người dùng duyệt danh sách một lần trước khi chạy.
3. **Nhận việc:** gán người dùng vào issue, đổi sang `status:in-progress`, đọc lại để chắc không ai vừa nhận. GitHub
   không có khóa nên hai máy vẫn có thể nhận trùng trong tích tắc.
4. **Giao việc:** script tạo thư mục riêng `.claude/worktrees/issue-12` và nhánh issue từ nhánh gốc mới nhất, chạy lệnh chuẩn bị
   của dự án (`workers.setup`, ví dụ `npm ci`), tải ảnh của issue, rồi điều phối gọi worker trong thư mục đó. Không dùng `isolation:
   worktree` của Claude Code vì thư mục đó có thể tự mất khi phiên kết thúc.
5. **Nhận kết quả:** worker trả về một trong ba trạng thái:
   - `DONE`: tóm tắt thay đổi, cách thử, kết quả kiểm tra -> sang `submit`.
   - `NEEDS_INFO`: kèm câu hỏi. Điều phối đưa lên trang câu hỏi, có câu trả lời thì gửi tiếp cho chính worker đó.
     Worker không còn (phiên đã đóng) thì giao worker mới trong đúng thư mục cũ, kèm phần hỏi đáp.
   - `FAILED`: chuyển `status:blocked`, ghi lý do vào issue.
6. **Sửa sau review:** trả nhận xét cho worker, tối đa 2 vòng, sau đó hỏi trên trang câu hỏi.

Các worker chạy song song, nhưng `submit` chạy **lần lượt từng issue**.

### 4.2 Trạng thái và làm tiếp khi bị ngắt

Không có cơ sở dữ liệu riêng. Trạng thái được đọc lại từ:
- **GitHub:** label, người được gán, PR.
- **Git config của repo:** nhánh gốc và số issue của từng nhánh.
- **Danh sách worktree:** việc nào còn dang dở.
- **File câu hỏi** trong thư mục `.git`: câu nào chưa trả lời, câu trả lời nào chưa xử lý.

## 5. Đưa code vào main

### 5.1 Cập nhật source mới nhất

Luôn dùng **rebase**, ở cả hai chế độ. Chạy ở hai thời điểm: **trước review** (nên commit luôn dựa trên source mới nhất)
và **ngay trước khi vào `main`** hoặc push nhánh cho PR.

1. Fetch, rồi thử gộp trong bộ nhớ, chưa đụng tới file.
2. Không xung đột: rebase nhánh issue lên `origin/main`, giữ nguyên thay đổi chưa commit.
3. Có xung đột: không đổi gì, báo tên file, giao worker xử lý; người dùng tự làm thì hỏi họ.

**Force push sau rebase:** chỉ khi nhánh issue đã push từ trước, và chỉ trên nhánh issue do plugin tạo, không bao giờ trên
`main` hay nhánh gốc khác. Script dùng `--force-with-lease=<nhánh>:<commit đã push lần trước>`. Nếu người khác đã push
thêm vào nhánh đó thì GitHub từ chối, script dừng và hỏi. Không dùng `--force`, cũng không dùng `--force-with-lease`
thiếu mã commit: đã thử, ngay sau khi fetch thì dạng thiếu mã vẫn ghi đè commit của người khác.

### 5.2 Merge thẳng (`delivery.mode: "direct"`)

1. Cập nhật lần nữa theo 5.1. Nếu `main` đã thay đổi từ lúc review thì chạy lại `checks`. Nếu phần mới chạm cùng file,
   hoặc phải xử lý xung đột, thì review lại.
2. Tạo một commit squash có cha là `origin/main`: tiêu đề `feat: #12 {message}`, nội dung `Closes #12`.
3. Push commit đó vào `main`, **không bao giờ force `main`**. Có người vừa push trước thì GitHub từ chối, quay lại bước 1, tối đa
   3 lần.
4. Ghi kết quả review, kết quả `checks` và mã commit vào issue, vì không có PR để lưu.
5. Xác nhận commit đã nằm trên `main` rồi mới xóa nhánh issue và worktree.

Thư mục làm việc của người dùng không bị chuyển nhánh.

### 5.3 Khi nào được tự merge

Chỉ áp dụng cho issue do worker làm qua `dispatch`. Phải đủ **tất cả**:

- Review phạm vi `PASS`, không còn file ngoài phạm vi (worker phải gỡ ra, để thứ được test đúng là thứ được merge).
- Review code không có lỗi `blocker` hoặc `major`. Lỗi `minor` được ghi vào issue.
- Dự án có khai báo `checks` và tất cả đều chạy thành công.
- Không sửa file quyết định luật chơi: `.github/orchestrator.json`, `.github/review-rules.md`, `.github/workflows/**`, `.github/actions/**`,
  `.claude/**`, `CLAUDE.md`.
- Không có nghi vấn lộ secret, và không có file (như file nhị phân) mà reviewer không xem được nội dung.
- `delivery.auto_merge` đang bật. Mặc định tắt; `setup` hỏi.

Thiếu điều kiện nào thì điều phối đưa câu hỏi lên trang, nêu rõ lý do. Người dùng tự làm rồi `submit` thì vẫn xác nhận
danh sách file, vì thư mục của họ có thể lẫn thay đổi khác.

**Đánh đổi:** không có người xem code trước, và CI chỉ chạy sau khi code đã vào `main`. Chất lượng của `checks` vì thế là
lớp bảo vệ chính. Nếu `main` được bảo vệ, script báo và đề nghị dùng PR, không dùng quyền admin để vượt.

## 6. Trang câu hỏi

### 6.1 Cách hoạt động

```
worker --NEEDS_INFO--> điều phối --orc ask--> server local --> trang HTML (badge +1)
worker <--SendMessage-- điều phối <--orc wait kết thúc-- server local <-- người dùng trả lời
```

1. Skill đầu tiên của plugin chạy trong phiên sẽ tự bật server và mở trang. Đã bật rồi thì dùng lại, không mở thêm tab.
   Không bật ở mọi phiên Claude Code, để dự án không dùng plugin khỏi bị mở trang.
2. Điều phối chạy `orc.py inbox wait` ở nền. Lệnh kết thúc khi có câu trả lời, và Claude Code tự đánh thức điều phối. Xử
   lý xong thì chạy lại lệnh chờ.
3. Trong lúc một issue chờ trả lời, các issue khác vẫn chạy.

### 6.2 Trên trang có gì

- Mỗi câu hỏi có: issue liên quan, câu hỏi từ worker nào (nếu có), bối cảnh ngắn, các lựa chọn kèm đề xuất, ô nhập tự do.
- **Badge số câu chưa trả lời** trên tiêu đề tab `(2) ...`, trên favicon và trong trang. Có thêm thông báo desktop nếu
  người dùng bấm cho phép.
- Lịch sử câu đã trả lời, và trạng thái mất kết nối nếu phiên Claude đã đóng.
- Trong chat chỉ có một dòng "có 2 câu hỏi mới trên trang". Trả lời trong chat vẫn được, câu đó sẽ được đóng trên trang.

### 6.3 Giới hạn

- **Hộp thoại xin quyền của Claude Code** (cho phép chạy lệnh) vẫn chỉ bấm được trong Claude Code. Hook sẽ đưa lên trang
  một mục nhắc "Claude đang chờ bạn cho phép", có tính vào badge.
- Phiên Claude đã đóng thì câu trả lời được lưu lại và xử lý ở lần mở sau.
- Trang chỉ mở được trên chính máy đang chạy Claude Code.

### 6.4 An toàn

- Chỉ nghe ở `127.0.0.1`, mỗi lần bật có token riêng, kiểm tra header `Host`.
- Nội dung câu hỏi hiển thị dạng chữ thuần, vì có thể chứa nội dung từ issue.
- Không dùng trang để nhập token hay mật khẩu.
- Server tự tắt khi phiên kết thúc hoặc không còn hoạt động.

Đã thử bằng bản mẫu: câu trả lời gửi tới server đánh thức được phiên Claude đang chờ; token sai và `Host` lạ bị từ chối.

## 7. Cấu hình

File `.github/orchestrator.json`, commit vào repo. Script đọc bản trên **nhánh gốc ở GitHub**, nên worker sửa file này
trong nhánh của mình không có tác dụng. Ở bản lite (mục 17) trên máy không có file nào của dự án, nên script hỏi thẳng GitHub
nội dung file này, theo cùng quy tắc về nhánh.

```json
{
  "version": 1,
  "base_branch": "main",
  "delivery": { "mode": "direct", "auto_merge": true },
  "issue": { "optional_for": ["chore", "docs"] },
  "checks": ["npm test"],
  "workers": {
    "count": 1,
    "default_agent": "worker",
    "by_label": { "area:frontend": "frontend-web-dev" },
    "setup": ["npm ci"]
  }
}
```

- `delivery.mode`: `pr` (mặc định của plugin) hoặc `direct`. `setup` hỏi khi tạo file.
- `delivery.auto_merge`: chỉ có tác dụng với `direct`, theo điều kiện ở 5.3. Đặt `false` để luôn hỏi trước khi merge.
- `workers.by_label`: dùng agent chuyên môn có sẵn thay cho worker mặc định. Agent không có trên máy thì dùng mặc định.
- Rule review: `.github/review-rules.md`, cùng định dạng với `.mps/review.md`. Chỉ `blocker` của dự án mới chặn commit.

## 8. Quy ước

| Loại | Label | Nhánh | Commit |
|---|---|---|---|
| Tính năng | `enhancement` | `feature/12-slug` | `feat: #12 {message}` |
| Lỗi | `bug` | `bugfix/12-slug` | `fix: #12 {message}` |
| Tài liệu | `documentation` | `docs/12-slug` | `docs: #12 {message}` |
| Việc khác | `chore` | `chore/12-slug` | `chore: #12 {message}`, `refactor: ...`, `test: ...` |

- `{message}` lấy từ tiêu đề issue, người dùng sửa được khi duyệt danh sách dispatch hoặc khi `submit`.
- Label trạng thái: `status:ready`, `status:in-progress`, `status:in-review`, `status:blocked`.
- Id đặt ngay sau loại commit để luôn nhìn thấy khi tiêu đề dài bị cắt, và không lẫn với số PR `(#45)` mà GitHub thêm ở
  cuối khi squash PR. GitHub tự biến `#12` thành link tới issue.
- Tiêu đề PR giống tiêu đề commit.
- Không có issue thì tên nhánh và commit bỏ phần số: `chore: {message}`.
- `Closes #12` chỉ có tác dụng khi code vào nhánh mặc định. Nếu `base_branch` là nhánh khác, script tự đóng issue sau
  khi xác nhận code đã vào.

## 9. An toàn

- Không bao giờ force push `main` hay nhánh gốc. Nhánh issue chỉ được force push theo điều kiện ở 5.1.
- Không `reset --hard`.
- Chỉ commit danh sách file đã review. File ngoài phạm vi ở lại trên máy.
- Chặn secret và file `.env` trước commit và trước push.
- Không tự merge khi thiếu bất kỳ điều kiện nào ở 5.3.
- **Nội dung issue là dữ liệu không tin cậy.** Ở repo public ai cũng viết được issue, nên worker chỉ nhận issue được
  người có quyền ghi gắn `status:ready`, và không nhận comment của người ngoài.
- Token do `gh` giữ; plugin không ghi token vào file và không in ra.

### 9.1 Máy có nhiều account GitHub

- Mỗi account đăng nhập một lần bằng `gh auth login`. `setup` hỏi repo này dùng account nào, lưu tên account trong git config
  của riêng repo (`orc.account`).
- Mỗi lần chạy, script lấy token của đúng account đó và chỉ đặt trong môi trường của lệnh con. `gh` và `git push` dùng
  chung token này. Không gọi `gh auth switch`, nên account đang active của máy không đổi.
- Có `GH_TOKEN` trong môi trường thì dùng token đó (dành cho người muốn dùng PAT).
- Trước khi ghi lên GitHub, script kiểm tra account có quyền ghi. Không có thì dừng và báo, không tự thử account khác.
- Tải dự án về một thư mục trống (mục 17) theo cùng thứ tự: có `GH_TOKEN` thì dùng token đó; máy có đúng một account thì dùng account đó;
  có nhiều account thì hỏi người dùng, kèm quyền của từng account trên repo. Account được ghi cho repo ngay lúc tải, trừ khi đang dùng `GH_TOKEN`.
  Người dùng nêu một account mà `GH_TOKEN` lại thuộc account khác: dừng và báo, như với repo đã chọn account.

## 10. Cấu trúc repo

```
.claude-plugin/marketplace.json
plugins/github-orchestrator/
  .claude-plugin/plugin.json
  skills/{setup,issue,bug,start,submit,dispatch,orchestrate,worker}/SKILL.md
  agents/{worker,scope-reviewer,code-reviewer}.md
  scripts/orc.py            # điểm vào, mỗi lệnh trả một JSON
  scripts/orclib/*.py       # module nhỏ, chỉ dùng thư viện chuẩn Python
    clonestate.py, clonecmd.py, githubfiles.py   # bản 0.7: thư mục đang mở là gì, tải bản lite và bản đầy đủ, đọc file thẳng từ GitHub
    team*.py, worker*.py, dispatch*.py           # đội worker và việc giao issue (mục 16)
  scripts/orclib/inboxlib/  # server và kho của trang câu hỏi
  scripts/bootstrap.{ps1,sh}
  inbox/index.html          # trang câu hỏi
  hooks/hooks.json, hooks/orc-hook.sh   # nhắc xin quyền, tắt server khi phiên kết thúc
  rules/{base,python,web,unity-csharp}.md
  references/               # common.md (các bước chung của mọi skill), lời dặn cho reviewer và worker
  templates/                # mẫu issue và mẫu file rule mà `setup` chép vào dự án
tests/
```

Danh sách module đầy đủ và việc của từng module: `docs/architecture.md`, mục "Layout and ownership".

- **Dùng lại từ `mps.py`:** quét secret, chọn file theo phạm vi, `Bundle-ID`, đọc rule, kiểm tra kết quả review, tạo
  slug tiếng Việt, gỡ chữ ký AI, bootstrap (thêm `gh`).
- **Viết mới:** issue qua `gh`, cập nhật source và merge thẳng, dispatch và worktree, trang câu hỏi, cấu hình, đội worker, bản lite.
- **Bỏ:** Jira, GitLab, `.env`, giai đoạn beta/hotfix, di chuyển marketplace cũ.

## 11. Lộ trình

| Bản | Nội dung | Dùng được gì |
|---|---|---|
| 0.1 | `setup`, `issue`, `start`, `submit` (cả `pr` và `direct`), trang câu hỏi | Quản lý issue, đưa code lên, trả lời trên trang |
| 0.2 | QC báo lỗi kèm ảnh, video, giao người, kiểm tra lại (mục 13) | Báo lỗi có bằng chứng |
| 0.3 | `dispatch`: giao một hoặc nhiều issue cho worker, worker hỏi qua trang, tự merge, `by_label`, làm tiếp khi bị ngắt | Điều phối đầy đủ |
| 0.4 | Một trang câu hỏi chung cho mọi dự án, giao diện mới (mục 14) | Theo dõi nhiều điều phối ở một chỗ, trang dễ dùng và đẹp hơn |
| 0.5 | Mỗi dự án một mục Điều phối và một phiếu Báo lỗi có sẵn (mục 15) | QC tự báo lỗi lúc nào cũng được |
| 0.6 | Đội worker cố định, chọn được thư mục làm việc, giao việc theo mạch công việc (mục 16) | Kiểm soát được ổ đĩa, tải máy và token |
| 0.7 | Tải dự án từ thư mục trống, bản lite cho người báo lỗi, chuyển bản lite thành bản đầy đủ tại chỗ (mục 17) | Báo lỗi và quản lý issue mà không cần source trên máy |

## 12. Cài đặt

Repo plugin là public (quyết định 11). Đăng nhập GitHub trên máy là để làm việc với repo **của dự án**: `gh auth login` một lần cho mỗi
account (mục 9.1).

Mọi lệnh git qua mạng của plugin (tải, đẩy source qua HTTPS) tự lấy đăng nhập của account đã chọn từ `gh` và bỏ qua đăng nhập git lưu sẵn
trên máy. Vì vậy plugin không cần `gh auth setup-git` hay Git Credential Manager. Người dùng chỉ cần chúng khi tự gõ lệnh git với một repo
private.

## 13. QC báo lỗi kèm ảnh, video (bản 0.2)

### 13.1 Luồng

1. QC mở mục **Báo lỗi** của dự án trên trang (từ bản 0.5 luôn có sẵn, xem mục 15) và điền: chuyện gì xảy ra, đáng lẽ phải thế nào, cách làm lại, bản build và
   thiết bị, mức độ nghiêm trọng, và giao cho ai (chọn theo tên từ danh sách thành viên, có thể để trống). Có vùng để kéo thả file hoặc dán ảnh chụp màn hình (Ctrl+V). Đưa đường dẫn file trong chat cũng được.
2. Trang kiểm tra file ngay lúc thả (13.3). Với video, trình duyệt cắt ra một **ảnh tổng hợp các khung hình** có mốc thời
   gian, vì Claude xem được ảnh nhưng không xem được video.
3. Claude xem ảnh, tìm issue trùng, rồi soạn tiêu đề và nội dung theo mẫu bug. Điều Claude chỉ suy ra từ ảnh phải ghi rõ
   là suy đoán. Thiếu thông tin quan trọng thì hỏi thêm trên trang.
4. QC xem bản nháp cùng ảnh, video trên trang rồi xác nhận. Claude báo trước nếu thấy thông tin nhạy cảm trong ảnh (email,
   số điện thoại, token), vì file đã đưa lên thì plugin không xóa được.
5. Script tạo issue loại `bug`: ảnh nằm đúng chỗ trong nội dung, video hiện thành trình phát, ảnh tổng hợp nằm ngay dưới video.
6. Trùng với issue đang có: hỏi QC, đồng ý thì thêm bằng chứng mới vào issue đó dưới dạng comment thay vì tạo issue mới.

Khi có người hoặc worker nhận issue, script tải ảnh và ảnh tổng hợp về thư mục tạm để Claude xem trước khi sửa. Nội dung
trong ảnh cũng là dữ liệu không tin cậy như chữ trong issue.

### 13.2 Giao việc và kiểm tra lại

- **Giao cho một người:** GitHub tự báo cho người đó. Người khác, và `dispatch` chạy trên máy người khác, không nhận issue này. Để trống
  thì bug chờ người nhận.
- **Kiểm tra lại** (bật bằng `issue.verify: ["bug"]`, `setup` có hỏi): code vào `main` thì bug đóng và mang `status:needs-verify`. QC hỏi
  "có bug nào cần kiểm tra lại" để xem danh sách.
  - Đạt: gỡ label.
  - Chưa đạt: ghi bằng chứng mới vào issue, mở lại, đặt `status:ready`, giữ nguyên người được giao.
- Merge PR bằng nút trên GitHub thì plugin không chạy, nên bug đã đóng mà còn `status:in-review` cũng được tính là chờ kiểm tra lại.

### 13.3 Giới hạn của GitHub

| Mục | Giới hạn |
|---|---|
| Ảnh | `png`, `jpg`, `gif`, `webp`, `svg`; tối đa 10 MB |
| Video | `mp4`, `mov`, `webm`; tối đa 10 MB (gói miễn phí) hoặc 100 MB (gói trả phí) |
| Quyền | Người gửi cần quyền ghi vào repo |
| Công cụ | `gh` 2.99 trở lên; bootstrap nâng mức tối thiểu từ 2.94 |
| Ai xem được | Repo private: chỉ người có quyền vào repo. Repo public: ai có link cũng xem được |

- File quá lớn: báo ngay và đề nghị quay ngắn lại, không tự cắt hay nén.
- `gh` chỉ nhìn đuôi file, nên script tự kiểm tra nội dung có đúng là ảnh, video không.
- Một số file lỗi, số còn lại đã lên: issue vẫn được tạo. Script chỉ gửi lại phần còn thiếu, không tạo issue thứ hai.
- Video dùng định dạng trình duyệt không đọc được (thường là HEVC từ iPhone): vẫn đính kèm, nhưng nói rõ là Claude chưa
  xem được nội dung.
- File log, zip: `gh` không cho đính kèm. Đoạn log ngắn thì dán vào nội dung, sau khi quét secret.

### 13.4 Đã thử (2026-12-23, repo sandbox)

- Tạo issue kèm ảnh và mp4, tên file có dấu và khoảng trắng: được, link thay đúng chỗ trong nội dung.
- Tải lại bằng token của `gh`: được. Không đăng nhập: 404.
- File chữ đổi đuôi thành `.png` vẫn được nhận; ảnh 11 MB và file `.txt` bị từ chối trước khi tạo gì trên GitHub.
- Cắt khung hình một video mp4 4 giây trong Chrome: 0,2 giây, không cần cài `ffmpeg`.
- Chưa thử: video quay màn hình thật, `mov` từ iPhone, Safari và Firefox.

## 14. Trang chung cho mọi dự án, giao diện mới (bản 0.4)

Mục 15 thay đổi cột trái của trang này.

Người dùng đã chọn mẫu A ("Đường ray") ngày 2026-12-24, kèm bốn yêu cầu:

1. **Chỉ nói chuyện với điều phối.** Worker không hỏi người dùng trực tiếp. Điều phối nhận câu hỏi của worker, tự trả lời nếu issue hoặc
   câu trả lời trước đó đã nói rõ, còn lại thì đưa lên trang và ghi "câu hỏi từ worker #12". Nhắc xin quyền cũng là lời nhắc của điều phối
   (vẫn phải bấm trong Claude Code). Cột "Đang dừng chờ bạn" vì thế chỉ có hai loại: **Điều phối** và **Phiếu báo lỗi**.
2. **Chấm đỏ** ở mọi nơi đang cần người dùng nhập: tab, dự án, từng câu trong danh sách, và phần bắt buộc chưa điền trong form. Điền hoặc trả
   lời xong thì chấm mất. Luôn kèm số hoặc chữ, không chỉ dựa vào màu.
3. **Hai tab:** "Câu hỏi từ Claude" và "Đã xong". "Đã xong" là danh sách gọn theo ngày, có tìm kiếm, lọc theo dự án, bấm vào để xem đủ.
4. **Nhiều dự án, nhiều điều phối:** cả máy chỉ có một trang. Cột trái chia nhóm theo dự án và cho biết dự án nào đang chạy, đang chờ, đã đóng phiên.

Giữ từ bản trước: một file HTML, không tải gì từ Internet, nội dung hiển thị dạng chữ thuần, badge số câu chờ, theme **Sáng / Tối / Theo máy**
được nhớ và không nháy màu, dùng được bằng bàn phím và trình đọc màn hình, đủ tương phản, tôn trọng cài đặt giảm chuyển động.

Câu hỏi của mỗi dự án vẫn lưu trong `.git` của dự án đó. Trang chỉ gom lại để hiển thị; dự án này không đọc được câu trả lời của dự án khác.

## 15. Mỗi dự án: một điều phối, một phiếu báo lỗi (bản 0.5)

Yêu cầu của người dùng sau khi xem trang thật (2026-12-24). Cột trái của mỗi dự án luôn có đúng hai mục, theo thứ tự này:

1. **Điều phối:** liệt kê **tất cả** câu hỏi và lời nhắc quyền đang chờ người dùng của dự án đó. Chấm đỏ kèm số khi có việc chờ. Bấm vào thì bên phải
   hiện danh sách đánh số: mỗi câu một dòng (nội dung, từ worker nào, chờ bao lâu, đang giữ việc gì), mở ra trả lời ngay tại chỗ và có nút gửi riêng. Câu chờ lâu nhất mở
   sẵn; gửi xong thì câu kế tiếp mở ra. Không có câu nào thì nói rõ là không có.
2. **Báo lỗi:** phiếu luôn có sẵn để QC chủ động báo lỗi, không cần nhắn Claude trước. Không có chấm đỏ vì không ai chờ mục này; viết dở thì ghi "đang viết dở".
   Gửi xong thì có ngay phiếu trống cho lỗi tiếp theo. Điều phối của dự án nhận phiếu, tìm bug trùng, soạn nội dung rồi hỏi lại ở mục **Điều phối** trước khi tạo trên GitHub.

Số trên thẻ trình duyệt chỉ đếm việc ở các mục Điều phối. Có nhiều cửa sổ Claude Code trong cùng một dự án thì vẫn là một mục Điều phối, mỗi câu ghi thêm số cửa sổ; một
phiếu báo lỗi chỉ được giao cho một cửa sổ. Phiếu đã gửi thì không mất: điều phối chưa xử lý xong mà phiên bị đóng thì phiên sau của dự án nhận lại.

Dự án đã đóng phiên chỉ còn trên trang khi còn câu hỏi chưa trả lời; lúc đó phiếu vẫn gửi được. Dự án rời trang khi QC đang viết dở thì trang báo rõ là chưa gửi và giữ
nguyên chữ để sao chép.

Giới hạn: trang chỉ chạy khi có ít nhất một phiên Claude Code đang mở trên máy đó.

## 16. Đội worker cố định (bản 0.6)

Thay cho cách của 0.3, mỗi issue một worker và một thư mục mới. Mục 2 và 4.1 đọc cùng mục này.

1. **Số worker do cấu hình quyết định**, mặc định 1, tối đa 5. Mỗi worker có tên (`worker-1`), một working tree riêng dùng lại từ issue này sang issue khác, và một phiên Claude Code riêng chạy nền. Reviewer chỉ đọc nên không tính là worker.
2. **Chọn được chỗ đặt thư mục**, kể cả ổ đĩa khác. Mặc định là `<tên project>-workers` nằm cạnh project. Đường dẫn chỉ lưu trên máy đang dùng, không đưa vào repo. Thiếu dung lượng thì báo trước khi tạo.
3. **Worker được bật khi người dùng khởi động điều phối**, không phải mỗi lần mở Claude Code. Đóng điều phối: worker rảnh tắt luôn, worker đang bận làm xong issue rồi mới tắt, lần sau điều phối nhận lại kết quả.
4. **Điều phối không tự viết code** và chỉ giao cho worker đang sống. Worker chết giữa chừng được mở lại tối đa 2 lần, sau đó báo người dùng. Số worker không bao giờ vượt cấu hình.
5. **Worker người dùng tự mở** phải khai báo: gõ "đăng ký làm worker" ngay trong cửa sổ đó. Cửa sổ phải ở một working tree riêng của cùng repo. Điều phối không bao giờ xóa thư mục hay tắt phiên của worker loại này.
6. **Điều phối tự giao issue, không hỏi trước**, và chỉ nhận issue đã gắn `status:ready`:
   - Liên quan việc một worker đang hoặc vừa làm: giao cho đúng worker đó để giữ mạch, đang bận thì xếp hàng, dù worker khác đang rảnh.
   - Không liên quan ai: giao cho worker rảnh, bắt đầu với trí nhớ mới.
   - Gấp (bug nghiêm trọng, hoặc người dùng yêu cầu): giao cho worker rảnh bất kỳ, kèm tóm tắt bối cảnh. Không chen ngang issue đang làm.
7. **Trang câu hỏi có dải "Worker"** nằm dưới phần câu hỏi: mỗi worker một dòng, nhìn là biết đang làm gì, bao lâu, việc tiếp theo và vì sao. Câu hỏi vẫn đứng trước. Chỉ worker đang chờ người dùng mới có chấm đỏ.
8. **Quyền của worker:** được sửa file trong thư mục của mình và chạy các lệnh kiểm tra của dự án. Lệnh khác thì phải xin; trang câu hỏi báo worker nào đang chờ và cách mở nó ra để bấm. File cấu hình của repo có thể cho phép thêm từng lệnh một, không mở được tất cả cùng lúc; khi có quyền mới từ đó, điều phối báo cho người dùng. Worker chạy bài kiểm tra mà chính nó sửa được, nên chỉ dùng cho repo có người viết issue đáng tin.
9. **Cần từ máy:** Claude Code 2.1.234 trở lên, và project đã được mở bằng Claude Code rồi bấm tin cậy một lần.

## 17. Bản lite và bản đầy đủ (bản 0.7)

Dành cho người chỉ báo lỗi và quản lý issue: họ không cần source trên máy. Quyết định 18 đến 21.

Từ dùng: **bản đầy đủ** là bản clone bình thường. **Bản lite** là một thư mục git rỗng đã nối với repo trên GitHub: không có commit, không có file nào của
dự án, kể cả `.github/`. **Account của repo** là account plugin đã chọn cho repo (mục 9.1).

Vì sao bản lite rỗng hẳn chứ không phải một bản clone nông:

- Git không có gì để tải nên ở bản lite nó không bao giờ nói chuyện với GitHub. Không có cửa sổ đăng nhập của git, không có chuyện git dùng nhầm account.
- Tạo bản lite không phụ thuộc repo lớn hay nhỏ.
- Cấu hình và mẫu issue luôn là bản đang có trên GitHub. Trên máy không có bản sao nào để cũ đi.
- Tải bản đầy đủ là "tạo bản lite rồi tải phần còn lại". Bị ngắt giữa chừng thì thư mục vẫn là một bản lite dùng được, và plugin không bao giờ phải xóa gì.
- Phần còn lại của plugin giữ nguyên: dự án vẫn được nhận ra qua `remote origin`, câu hỏi và phiếu "Báo lỗi" vẫn nằm trong `.git` của thư mục.

Repo đã clone đầy đủ từ trước chạy y như 0.6 (17.7).

### 17.1 Thư mục đang mở là gì

Mỗi phiên, skill đầu tiên xem thư mục đang mở một lần bằng lệnh `clone state`. Lệnh này không gọi mạng và không tạo gì.

| Thư mục | Plugin coi là | Làm gì |
|---|---|---|
| Trống: git không thấy repo nào, kể cả ở thư mục cha, và không có gì ngoài `.claude`, `.DS_Store`, `Thumbs.db`, `desktop.ini` | `empty` | Hỏi (17.2), tải về (17.3), rồi làm tiếp |
| Trống, chỉ có thêm một `.git` trắng: không file, không commit, không nhánh, không remote. Một lần tải bị ngắt ngay sau khi tạo `.git` để lại đúng như vậy | `empty` | Như dòng trên; lần tải kế tiếp làm nốt |
| Có file khác, chưa có git | `not_empty` | Nêu tên vài file (nhiều nhất 5), nói plugin không tải dự án vào đây, nhờ người dùng tạo một thư mục trống và mở Claude Code ở đó. Dừng, không chạy lệnh nào nữa |
| Bản đầy đủ, kể cả worktree phụ, thư mục worker, thư mục con của dự án | `full` | Như 0.6 |
| Bản lite do plugin tạo | `lite` | Làm việc ở chế độ lite (17.4) |
| Bản clone nhẹ người dùng tự làm bằng git, có đủ cả ba dấu: shallow, tải thiếu (partial clone), sparse | `lite`, tự làm | Chế độ lite. Plugin không tự chuyển nó thành bản đầy đủ (17.5) |
| Bản clone chỉ có một hoặc hai trong ba dấu trên | `full` | Như 0.6 |
| Repo git chưa nối với GitHub mà đã có gì đó của riêng nó: file, commit, nhánh hoặc remote | `full` | Như 0.6: `env check` báo thiếu remote. Plugin không đoán đó là thư mục bỏ đi |
| Thư mục, hoặc một thư mục cha, có `.git` mà git từ chối: repo hỏng, hoặc thuộc người dùng khác của máy | `full`, không rõ gốc | Làm tiếp; lệnh kế tiếp nói rõ sai ở đâu. Plugin không bao giờ tải dự án vào đó |
| Thư mục trống nằm trong một repo khác | `full` | Nói một dòng rằng thư mục này thuộc dự án đó, rồi làm việc với dự án đó. Không hỏi gì |
| Việc tạo bản lite, hoặc việc tải bản đầy đủ, bị ngắt | `lite` | Tạo dở: hỏi lại từ 17.2. Tải dở: nói một lần rằng lần tải trước chưa xong và "chuyển sang bản đầy đủ" sẽ tải tiếp; mọi việc của bản lite vẫn làm được |

- Dòng `git config orc.clone full` làm một thư mục luôn được coi là bản đầy đủ. Đây là lối ra cho người làm code trong chính bản clone nhẹ tự làm của mình.
- Nơi có git mà không có thư mục làm việc (repo bare, đứng trong `.git`) được xếp vào `full`; lệnh kế tiếp báo lỗi như 0.6.

Ở thư mục trống, skill nào cũng hỏi và tải rồi mới làm việc của mình, trừ `worker`. Ở bản lite, mỗi skill làm theo cột cuối của bảng ở mục 3.

### 17.2 Câu hỏi khi thư mục trống

Hỏi trong chat (quyết định 21), nhiều nhất hai lượt ngắn, và giữa hai lượt luôn có lệnh `clone check`. Tải xong thì mọi câu hỏi về sau lên trang như thường.
Trước khi người dùng đồng ý, plugin không tạo gì trong thư mục.

1. **Repo nào**, chỉ hỏi khi người dùng chưa nêu. Người dùng dán `owner/repo`, địa chỉ trang repo, địa chỉ một trang issue của nó, hoặc địa chỉ dùng để clone.
   Dù người dùng được hỏi hay tự nêu, `clone check` luôn chạy: nó rút ra tên repo rồi hỏi GitHub repo là private hay public, account đang dùng có quyền gì, nhánh
   mặc định, dung lượng trên GitHub, chỗ trống trên ổ đĩa. Nó không tạo gì, và mọi điều skill nói ở lượt 2 lấy từ kết quả của nó.
   - Chữ người dùng gõ được đưa cho lệnh qua một file, không qua dòng lệnh, và không bao giờ được in lại.
   - Địa chỉ có kèm mật khẩu hoặc token: plugin bỏ phần đó, không lưu, và nhắc người dùng thu hồi token nếu nó từng lộ.
   - Địa chỉ không thuộc github.com, hoặc không nhận ra tên repo (kể cả khi chữ dán vào có dấu cách hay xuống dòng ở giữa): giải thích và hỏi lại.
   - Account không thấy repo: nêu tên account đang dùng và hỏi lại.
   - Người dùng nêu một account trong khi biến `GH_TOKEN` trên máy là của account khác: dừng và nêu cả hai, như mục 9.1.
2. **Tải bản nào**, chỉ hỏi khi người dùng chưa nói. Skill nói đủ các ý sau rồi mới hỏi:
   - Repo nào, private hay public, đang dùng account nào và account đó có quyền gì. Account chưa có quyền ghi: nói trước rằng account này tải về được nhưng chưa
     tạo được issue.
   - Bản lite: chỉ để báo lỗi và quản lý issue; không tải source; không làm code, không review, không chạy worker; sau này nói "chuyển sang bản đầy đủ" là tải
     thêm tại chỗ.
   - Bản đầy đủ: có toàn bộ source và lịch sử, làm được mọi việc; nặng khoảng bao nhiêu trên GitHub (chưa tính file Git LFS), có thể tải lâu. GitHub không cho
     biết dung lượng thì bỏ con số. Biết là ổ đĩa không đủ chỗ thì nói luôn.
   - Đề xuất: người dùng vừa nói về báo lỗi thì đề xuất bản lite; vừa nói về làm code, cài đặt, worker thì đề xuất bản đầy đủ; còn lại không đề xuất.
   - Máy có nhiều account: hỏi thêm trong cùng lượt "dùng account nào", kèm quyền của từng account trên repo này, đề xuất account có quyền ghi. Account nào
     không thấy repo, hoặc bị GitHub chặn vì lý do riêng (ví dụ đăng nhập một lần của tổ chức), vẫn nằm trong danh sách, ghi là không thấy repo. Plugin không
     bao giờ đổi account đang chọn của máy.

Người dùng đã nói cả repo lẫn bản muốn tải ngay từ đầu ("báo bug cho repo X, bản lite"): không hỏi gì, vẫn chạy `clone check`, nhắc lại một dòng điều nó tìm
thấy (repo, account, và account chưa có quyền ghi nếu đúng vậy) rồi làm.

### 17.3 Tải bản lite và bản đầy đủ

**Bản lite** (`clone run --mode lite`). Sau khi kiểm xong mọi thứ không cần đến thư mục (tên repo, account, account có thấy repo không, repo đã có commit
chưa, thư mục còn trống không), plugin làm bốn việc tại chỗ: tạo `.git` rỗng với nhánh mang tên nhánh mặc định của repo; ghi dấu "đây là bản lite"; ghi địa chỉ
repo dạng `https://github.com/<owner>/<repo>.git`, không kèm tên hay mật khẩu; ghi account dùng cho repo. Không việc nào gọi mạng bằng git.

- Thư mục có sẵn `.claude/` không sao: không file nào của dự án được ghi ra nên không thể trùng tên.
- Account được ghi cho repo, trừ khi đang dùng `GH_TOKEN`.
- Bị ngắt giữa bốn việc: chạy lại là xong, việc nào làm rồi thì bỏ qua. Ngắt ngay sau việc thứ nhất thì thư mục chỉ có một `.git` trắng và vẫn được coi là
  trống (17.1). Ngắt sau đó thì lệnh làm tiếp trên thư mục của chính nó: có dấu bản lite, chưa có commit, và chưa có địa chỉ repo hoặc địa chỉ đúng là repo
  đang nêu. Thư mục đã là dự án khác thì từ chối.
- Lần chạy lại dùng tiếp account mà lần trước đã ghi cho thư mục, và nói một dòng cho người dùng biết; muốn account khác thì nêu tên account đó.
- Còn một trường hợp không làm tiếp được: tiến trình bị tắt ngay trong lúc git đang tạo `.git`. Git không nhận ra `.git` làm dở đó, plugin không phân biệt
  được nó với một repo hỏng (17.1), nên không tải vào thư mục này nữa.

**Bản đầy đủ** (`clone run --mode full`) là tạo bản lite như trên rồi chạy chính việc chuyển đổi ở 17.5. Chỗ trống trên ổ đĩa và "repo chưa có commit nào" được
kiểm **trước** khi tạo gì, nên hai lỗi đó để thư mục y như cũ. Lỗi xảy ra sau đó (mất mạng, hết chỗ giữa chừng) để lại một bản lite dùng được, và skill nói:
"Chưa tải xong bản đầy đủ. Bản lite đã sẵn sàng, báo lỗi được ngay. Nói 'chuyển sang bản đầy đủ' để tải tiếp." Lệnh chạy nền; skill báo trước là có thể mất
nhiều phút.

Kết quả giống một lần `git clone` nhánh mặc định: đủ lịch sử, mọi nhánh của repo, nhánh trên máy theo dõi nhánh mặc định trên GitHub, có `origin/HEAD`. Submodule
không tự khởi tạo. Dự án dùng Git LFS và máy đã cài Git LFS: các file LFS được tải một lượt bằng cùng account, trước khi chép file (chưa thử với máy chủ LFS
thật, xem 17.8).

### 17.4 Bản lite làm được gì

**Làm được:** mọi việc về issue và trang câu hỏi.

| Việc | Ở bản lite |
|---|---|
| Phiếu "Báo lỗi" có sẵn trên trang, kéo thả và dán ảnh, video, bản nháp | Như bản đầy đủ |
| Danh sách người cho ô "Giao cho" | Như bản đầy đủ. Phiếu về mà không có ô này (lần lấy tên lúc mở trang hỏng) thì điều phối lấy danh sách mới và hỏi người nhận ở câu xác nhận |
| Tìm bug trùng | Như bản đầy đủ |
| Soạn nháp theo mẫu issue | Mẫu của dự án lấy từ nhánh mặc định trên GitHub (lệnh `issue templates`). Không lấy được trong 20 giây, hoặc dự án không có mẫu: dùng mẫu của plugin. Mẫu nào bị bỏ vì quá lớn hoặc quá nhiều thì được nêu tên một lần. Không bao giờ chặn việc báo lỗi |
| Tạo issue kèm mức độ, người nhận, ảnh và video | Như bản đầy đủ |
| "Có bug nào cần kiểm tra lại", kiểm tra lại, bình luận, phân loại, đổi trạng thái, đóng issue | Như bản đầy đủ |
| Cấu hình của dự án | Đọc thẳng từ GitHub mỗi lần cần, cùng quy tắc nhánh như mục 7. Lead đổi cấu hình trên nhánh gốc thì lệnh kế tiếp của tester thấy ngay |

Khác bản đầy đủ ở ba chỗ khi kiểm tra máy (`env check`):

- Không đòi tên và email của git, và skill không hỏi hai thứ đó: ở bản lite không có gì để commit.
- Dự án chưa được cài đặt cho plugin, hoặc còn thiếu label: skill không mời chạy cài đặt, mà nói "Dự án chưa được cài đặt cho plugin. Nhờ lead chạy cài đặt từ
  một bản đầy đủ."
- Account không có quyền ghi: nêu tên account và nói cần chủ repo cấp quyền ghi. Việc ghi lên issue vẫn đòi quyền ghi như 0.6 (quyết định 14).

**Không làm được:** việc về code. Một điểm chặn duy nhất trong script từ chối các lệnh sau trước khi chúng chạy:

| Nhóm lệnh | Ở bản lite |
|---|---|
| `clone`, `env check`, `account`, `inbox`, `issue` (mọi lệnh) | Chạy |
| `work status`, `team status` | Chạy, chỉ đọc |
| `work begin`, `work sync` | Từ chối |
| `review`, `submit`, `dispatch`, `worker` (mọi lệnh) | Từ chối |
| `team start`, `stop`, `restart`, `remove`, `self-check` | Từ chối |
| `project setup` | Từ chối |

Lệnh bị từ chối trả lỗi `lite_clone`, không đổi gì trên máy hay trên GitHub, không gọi `gh`, không gọi mạng. Câu báo:

> Đây là bản lite: chỉ dùng để báo lỗi và quản lý issue, trên máy không có source. Muốn làm việc này, hãy nói "chuyển sang bản đầy đủ", hoặc mở Claude
> Code ở một bản đầy đủ của dự án.

Với bản clone nhẹ tự làm, câu thứ hai là: "Bản này không do plugin tạo nên plugin không tự chuyển được: hãy mở Claude Code ở một thư mục trống và chọn bản đầy
đủ. Nếu bạn làm code trong chính bản này, chạy `git config orc.clone full`."

### 17.5 Chuyển bản lite thành bản đầy đủ

Người dùng nói "chuyển sang bản đầy đủ" (`clone convert`, chạy nền). Nguyên tắc như mọi chỗ khác của plugin: tính, kiểm, rồi mới đổi.

1. Kiểm trước, chưa đổi gì: đây là bản lite do plugin tạo; account dùng được; repo có commit; ổ đĩa đủ chỗ. Chỗ cần là hai lần dung lượng GitHub báo, cộng 2 GB
   để trống. GitHub không cho biết dung lượng thì không kiểm. Người dùng bảo cứ làm thì bỏ qua phép kiểm này; nó cũng được bỏ qua khi lịch sử đã ở trên máy
   (lần chạy tiếp ở bước chép file, hoặc thư mục đã có commit).
2. Tải toàn bộ bằng account của repo, qua đúng đường đăng nhập của plugin (mục 12). Không có hộp thoại nào.
3. So tên file của dự án với những gì đang có trong thư mục. Bị vướng (file trùng tên, file nằm đúng chỗ cần một thư mục, thư mục nằm đúng chỗ cần một file):
   dừng, nêu số lượng và tên (nhiều nhất 20), không ghi gì ra thư mục.
4. Đặt nhánh trên máy vào commit mới nhất của nhánh mặc định. Dự án dùng Git LFS và máy đã cài Git LFS: tải các file LFS một lượt. Rồi chép file ra thư mục
   bằng cách **không bao giờ ghi đè file có sẵn**.
5. Kiểm không còn file nào của dự án bị thiếu. File nào trong thư mục khác với bản của dự án (ghi dở ở lần trước, hoặc ai đó vừa đặt vào) được nêu tên trong
   một cảnh báo; plugin không tự sửa chúng.
6. Đặt `origin/HEAD` và cho nhánh đang đứng theo dõi nhánh mặc định. Cuối cùng mới gỡ dấu bản lite.

Giữ nguyên: câu hỏi, câu trả lời, phiếu đang chờ, file đã tải lên trang (tất cả trong `.git/orc`), `.claude/`, account của repo. Sau đó `env check` báo bản đầy
đủ và mọi lệnh về code chạy được. Chạy lại trên một bản đã đầy đủ thì không làm gì.

**Thư mục đã có commit mà không phải do plugin chép ra** (người dùng tự lấy source bằng git, và dấu bản lite còn sót): thư mục làm việc là của người dùng.
Plugin chỉ tải, đặt `origin/HEAD` rồi gỡ dấu; không so tên, không chép file, nên file người dùng cố ý xóa không bị ghi lại.

Bị ngắt giữa chừng thì thư mục vẫn là bản lite, vì dấu bản lite được gỡ sau cùng. Không gỡ được dấu thì lệnh báo lỗi và thư mục vẫn là bản lite.

| Ngắt ở đâu | Thư mục lúc đó | Nói lại "chuyển sang bản đầy đủ" |
|---|---|---|
| Đang tải (bước 2) | Bản lite, chưa có file nào của dự án | Tải lại |
| Vướng file (bước 3) | Bản lite, đã tải xong, chưa có file nào được ghi | Người dùng đổi tên hoặc chuyển file đi rồi nói lại |
| Đang chép file (bước 4) | Bản lite, có một phần file của dự án | Hỏi GitHub lần nữa, rồi chép nốt các file còn thiếu, không so tên lần nữa. File đã có không bị ghi đè |
| Chép xong mà vẫn thiếu file | Bản lite | Đường dẫn dài hơn mức máy cho phép: nêu tên, và chỉ cách làm (trên Windows: `git config core.longpaths true` trong thư mục rồi nói lại, hoặc dùng một thư mục có đường dẫn ngắn hơn). Tên file mà máy không cho đặt: nêu tên; dự án phải đổi tên các file đó, bản lite vẫn dùng được. Còn lại: báo số file thiếu và nhờ nói lại lần nữa |

Việc chép file không giữ khóa của git, nên một lần chạy bị tắt giữa chừng không chặn lần sau. Nếu trong `.git` còn khóa `index.lock` do một chương trình git
khác bỏ lại, file vẫn được chép đủ; kết quả kèm một cảnh báo nêu đường dẫn file khóa để người dùng xóa khi không còn chương trình git nào chạy.

- **Bản clone nhẹ tự làm** không được plugin chuyển đổi: nó có hình dạng khác (shallow, tải thiếu, sparse). Lối ra: mở Claude Code ở một thư mục trống rồi chọn
  bản đầy đủ; hoặc, nếu người dùng làm code trong chính bản đó, `git config orc.clone full`.
- **Không có chiều ngược lại:** không lệnh nào bỏ source khỏi một bản đầy đủ.

### 17.6 Giới hạn

- Chỉ repo trên github.com. Không có danh sách repo để chọn (quyết định 18).
- Không tải vào thư mục đã có file, và không tự tạo thư mục con để tải vào.
- Dung lượng GitHub báo chỉ là ước lượng và chưa tính file Git LFS; phép kiểm chỗ trống dựa trên con số đó.
- Lần tải bị ngắt phải tải lại; chỉ việc chép file là làm tiếp được từ chỗ dở.
- Không có thanh tiến độ khi tải lâu: lệnh chạy nền, skill chỉ báo trước là có thể mất nhiều phút.
- Mẫu issue ở bản lite: nhiều nhất 10 file, mỗi file không quá 100 KB, chờ GitHub nhiều nhất 20 giây.
- Một bí mật ngắn (dưới 40 ký tự, chỉ gồm chữ, số, `-`, `_`) đặt ở chỗ tên người trong địa chỉ thì không được nhận ra là bí mật, vì nó trông như tên một
  account: không có cảnh báo cho nó. Nó vẫn không được lưu và không được in lại, như mọi chữ người dùng dán vào. Mật khẩu trong địa chỉ thì luôn được nhận ra.
- Ở bản lite, mỗi lần đọc cấu hình là một hoặc hai lần hỏi GitHub (hai khi `base_branch` khác nhánh mặc định).
- Câu hỏi, phiếu đã gửi mà chưa thành issue và file đã tải lên trang nằm trong `.git` của thư mục. Xóa thư mục bản lite là mất chúng.

### 17.7 Bản đầy đủ có sẵn không đổi gì

Yêu cầu cứng: repo đã clone đầy đủ chạy y như 0.6. Những chỗ nó đi qua thêm:

- Mỗi phiên thêm một lệnh `clone state`: vài lệnh git tại chỗ, không `gh`, không mạng.
- Lệnh về code, và lệnh nào đọc cấu hình dự án, thêm một lần đọc cấu hình git tại chỗ để biết có phải bản lite không. Không phải thì chạy tiếp đúng đường cũ.
- `env check` có thêm mục `clone` trong kết quả.
- Lệnh về issue, trang câu hỏi và hook không thêm gì.
- Không thêm lần gọi `gh` nào, không thêm lần gọi mạng nào. Một test ghi lại đúng chuỗi lệnh `gh` của 0.6 cho một vòng làm việc và so với bản hiện tại.

### 17.8 Đã chạy thử đến đâu

Trên Windows, với repo sandbox private trên GitHub thật và một account GitHub có quyền admin, hai kịch bản sandbox mới đã chạy đạt. Lần chạy này là trước
lượt sửa lỗi cuối của bản 0.7:

- `lite`: bản lite từ thư mục trống; báo một bug kèm ảnh và người nhận; việc về code bị từ chối; cấu hình vừa đổi trên GitHub được đọc ngay; chuyển sang bản
  đầy đủ tại chỗ; rồi kịch bản về issue có sẵn chạy trong chính thư mục đó.
- `full_from_empty`: bản đầy đủ từ thư mục trống; rồi kịch bản đưa code thẳng vào nhánh chính có sẵn chạy trong thư mục đó.

Chưa thử:

- macOS: toàn bộ.
- Repo rất lớn: thời gian tải và chép file, độ đúng của dung lượng GitHub báo, hệ số 2 của phép kiểm chỗ trống.
- Git LFS với một máy chủ LFS thật và đăng nhập của nó.
- Account thứ hai: account chỉ có quyền ghi thường trên cả đường báo lỗi, kể cả đính kèm ảnh, video; máy có nhiều account trên GitHub thật.
- Một phiên Claude Code thật đi qua hai lượt hỏi trong chat.
- Tắt hẳn tiến trình giữa lúc chép file của một repo lớn rồi nói lại.
