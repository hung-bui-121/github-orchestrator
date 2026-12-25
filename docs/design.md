# Thiết kế github-orchestrator

Trạng thái: **đã duyệt** (2026-12-23), bản 0.1 và 0.2 đã xong, đang làm bản 0.3. Chi tiết kỹ thuật: `docs/architecture.md`.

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
| 11 | Repo plugin để private. |
| 12 | Commit message có id issue: `feat: #12 {message}`, `fix: #12 {message}`...; không có chữ ký agent. |
| 13 | Dùng `gh`, mỗi repo gắn cố định một account GitHub. PAT chỉ là đường dự phòng qua biến `GH_TOKEN`. |
| 14 | QC báo lỗi kèm ảnh, video qua form trên trang câu hỏi. QC có quyền ghi vào repo. |
| 15 | Bug có mức độ nghiêm trọng: `severity:critical`, `severity:major`, `severity:minor`. |
| 16 | Bug sửa xong chờ QC kiểm tra lại: đạt thì gỡ `status:needs-verify`, chưa đạt thì mở lại kèm bằng chứng mới. |
| 17 | QC giao được bug cho một người cụ thể trong team ngay khi báo lỗi. |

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

| Skill | Khi nào dùng |
|---|---|
| `setup` | Lần đầu trong một repo: kiểm tra quyền, tạo cấu hình, label, issue template, file rule |
| `issue` | Tạo (có tìm trùng), xem, phân loại, chia thành issue con, đặt quan hệ chặn |
| `bug` (0.2) | QC báo lỗi kèm ảnh, video (mục 13) |
| `start` | Người dùng tự làm một issue: tạo nhánh từ issue |
| `submit` | Đưa thay đổi lên: review, xác nhận, commit, rồi PR hoặc merge thẳng |
| `dispatch` | Giao một hoặc nhiều issue cho worker, theo dõi, rồi đưa từng kết quả qua `submit` |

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
trong nhánh của mình không có tác dụng.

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

## 10. Cấu trúc repo

```
.claude-plugin/marketplace.json
plugins/github-orchestrator/
  .claude-plugin/plugin.json
  skills/{setup,issue,start,submit,dispatch}/SKILL.md
  agents/{worker,scope-reviewer,code-reviewer}.md
  scripts/orc.py            # điểm vào, mỗi lệnh trả một JSON
  scripts/orclib/*.py       # module nhỏ, chỉ dùng thư viện chuẩn Python
  scripts/bootstrap.{ps1,sh}
  inbox/index.html          # trang câu hỏi
  hooks/hooks.json          # nhắc xin quyền, tắt server khi phiên kết thúc
  rules/{base,python,web,unity-csharp}.md
  references/, templates/
tests/
```

- **Dùng lại từ `mps.py`:** quét secret, chọn file theo phạm vi, `Bundle-ID`, đọc rule, kiểm tra kết quả review, tạo
  slug tiếng Việt, gỡ chữ ký AI, bootstrap (thêm `gh`).
- **Viết mới:** issue qua `gh`, cập nhật source và merge thẳng, dispatch và worktree, trang câu hỏi, cấu hình.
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

## 12. Cài đặt khi repo private

Mỗi thành viên cần quyền đọc repo plugin, và máy đã lưu đăng nhập GitHub (`gh auth login` rồi `gh auth setup-git`, hoặc Git
Credential Manager). Khi đó cài đặt và tự cập nhật đều hoạt động.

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
