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
| 12 | Commit message có id issue: `feat: #12 {message}`, `fix: #12 {message}`...; không có chữ ký agent. Ở dự án bật kiểm tra lại, commit sửa bug viết `fix: issue #12 {message}` (quyết định 23). |
| 13 | Dùng `gh`, mỗi repo gắn cố định một account GitHub. PAT chỉ là đường dự phòng qua biến `GH_TOKEN`. |
| 14 | QC báo lỗi kèm ảnh, video qua form trên trang câu hỏi. QC có quyền ghi vào repo. |
| 15 | Bug có mức độ nghiêm trọng: `severity:critical`, `severity:major`, `severity:minor`. |
| 16 | Bug sửa xong chờ kiểm tra lại: đạt thì đóng bug và gỡ nhãn chờ, chưa đạt thì trả về `status:ready` kèm bằng chứng mới. Từ 0.7, ai kiểm tra và bug mở hay đóng trong lúc chờ: quyết định 22 đến 24. |
| 17 | QC giao được bug cho một người cụ thể trong team ngay khi báo lỗi. |
| 18 | Mở Claude Code ở thư mục trống thì plugin hỏi repo nào và tải bản đầy đủ hay bản lite. Repo được nêu bằng cách dán `owner/repo` hoặc bất kỳ địa chỉ github.com nào của nó; không có danh sách để chọn. Thư mục có file mà chưa có git: không tải vào đó, người dùng mở Claude Code ở một thư mục trống. |
| 19 | Bản lite không có source: làm được mọi việc về issue (báo lỗi kèm ảnh, giao người, tìm trùng, kiểm tra lại, bình luận, phân loại, đóng); việc về code bị plugin từ chối. Chuyển sang bản đầy đủ tại chỗ được; không có chiều ngược lại. |
| 20 | Bản lite là một thư mục git rỗng, không chứa file nào của dự án. Ở đó plugin không đọc repo bằng git: cấu hình và mẫu issue lấy thẳng từ GitHub bằng account của repo. |
| 21 | Câu hỏi "repo nào, lite hay đầy đủ" được hỏi trong chat, vì chưa có dự án thì chưa có trang. Đây là ngoại lệ của quyết định 10. |
| 22 | Bug có nguồn gốc. Bug Claude tự thấy trong lúc làm việc, kể cả khi người dùng bấm đồng ý cho tạo, là bug của agent và mang label `origin:agent`. Mọi bug khác là bug do người báo, và người kiểm tra là người đã báo, tức tác giả issue; bug tạo trên github.com hoặc có từ trước 0.7 cũng vậy. Bản lite không tạo bug mang dấu agent. |
| 23 | Ở dự án bật kiểm tra lại (`issue.verify`): bug của agent sửa xong thì đóng luôn; bug do người báo sửa xong vẫn **mở** và chờ người báo. Bug mà người báo không còn tài khoản GitHub, và bug do một ứng dụng hay tích hợp tạo ra, cũng đóng luôn khi bản sửa vào: không bug nào nằm mở mà không ai được hỏi, và ứng dụng thì không bao giờ bấm nút hay xem trang được. Cái giá được chấp nhận: commit và pull request của loại issue được kiểm tra không còn dùng cách viết khiến GitHub tự đóng issue, tiêu đề là `fix: issue #20 Sửa nút Lưu`; đóng hay không do một dòng trong thân quyết định. Dự án không bật vẫn `fix: #20 …` và không đổi gì. |
| 24 | Trang câu hỏi có mục "Chờ bạn kiểm tra": mỗi thành viên chỉ thấy bug do chính mình báo đang chờ. Mỗi bug một nút duy nhất, việc của nó là đóng issue. Mục có số riêng, không cộng vào số trên thẻ trình duyệt. "Chưa hết lỗi" vẫn nói trong chat kèm bằng chứng. |
| 25 | Người dùng nhắn được cho điều phối ngay trên trang, không phải sang terminal. Chỉ nhắn điều phối, không nhắn worker. Tin là lời của người dùng, như gõ trong chat, nhưng không phải là đồng ý cho một hộp thoại xin quyền. |
| 26 | Chỉ thẻ trình duyệt đã bật điều khiển mới nói thay người dùng được. Tải lại trang là mất, phải bật lại. |
| 27 | Tab "Hoạt động" cho xem điều phối và worker đang làm gì. Dữ liệu chỉ nằm trong bộ nhớ của trang, không ghi ra ổ đĩa. |
| 28 | Lệnh và hook chỉ tin trang chứng minh được nó giữ khóa nằm trong thư mục người dùng. Thứ nằm trong thư mục dự án không chỉ đường tới trang được. |
| 29 | Tin của người dùng chỉ lưu trong thư mục người dùng, không bao giờ trong dự án. Cái giá được chấp nhận: mất thư mục đó, hoặc dời dự án đi chỗ khác, thì mất các tin còn chờ mà không có báo. |
| 30 | Người dùng bật được việc duyệt quyền ngay trên trang, cho cả điều phối và worker. Tắt sẵn; chỉ thẻ đã bật điều khiển quyết được, trên đúng nội dung đang hiện. Mọi lỗi đều trả về hộp thoại của Claude Code. |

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
| `bug` (0.2) | QC báo lỗi kèm ảnh, video (mục 13); kiểm tra lại bug đã sửa (mục 18) | Như thường, cả báo lỗi lẫn kiểm tra lại |
| `start` | Người dùng tự làm một issue: tạo nhánh từ issue | Không chạy. Nói câu từ chối của bản lite (17.4) |
| `submit` | Đưa thay đổi lên: review, xác nhận, commit, rồi PR hoặc merge thẳng | Không chạy. Nói câu từ chối của bản lite |
| `dispatch` | Giao một hoặc nhiều issue cho worker, theo dõi, rồi đưa từng kết quả qua `submit` | Không chạy. Nói câu từ chối của bản lite |
| `orchestrate` (0.6) | Cửa sổ này thành điều phối: mở trang câu hỏi, bật đội worker, làm tiếp việc dở, giao các issue sẵn sàng; dừng, bật lại, gỡ worker (mục 16) | Mở trang và chờ phiếu báo lỗi, không bật worker. Dự án có bật kiểm tra lại bug thì liệt kê luôn bug đang chờ người dùng này |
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

Ở dự án bật kiểm tra lại, bug do người báo không đóng ở bước cuối: nó ở lại mở và chờ người báo (mục 18).

### 4.1 Dispatch

1. **Chọn issue:** có `status:ready`, đang mở, không bị issue đang mở khác chặn, chưa có người khác nhận. Issue đã sửa xong, chỉ còn chờ người báo kiểm tra
   (mục 18) thì không chặn issue khác.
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
2. Tạo một commit squash có cha là `origin/main`: tiêu đề `feat: #12 {message}`, nội dung `Closes #12`. Bug chờ người báo kiểm tra: tiêu đề
   `fix: issue #12 {message}`, nội dung `Refs #12`, và issue không bị đóng (18.2).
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
2. Điều phối chạy `orc.py inbox wait` ở nền. Lệnh kết thúc khi có câu trả lời, phiếu báo lỗi hay tin nhắn, và Claude Code
   tự đánh thức điều phối. Lệnh chờ được chạy lại ngay sau đó.
3. Trong lúc một issue chờ trả lời, các issue khác vẫn chạy.

### 6.2 Trên trang có gì

- Mỗi câu hỏi có: issue liên quan, câu hỏi từ worker nào (nếu có), bối cảnh ngắn, các lựa chọn kèm đề xuất, ô nhập tự do.
- **Badge số câu chưa trả lời** trên tiêu đề tab `(2) ...`, trên favicon và trong trang. Có thêm thông báo desktop nếu
  người dùng bấm cho phép.
- Lịch sử câu đã trả lời, và trạng thái mất kết nối nếu phiên Claude đã đóng.
- Từ 0.7, dự án bật kiểm tra lại có thêm mục "Chờ bạn kiểm tra" (mục 18). Mục này có số riêng, không tính vào badge.
- Từ 0.7, mục Điều phối có thêm ô "Nhắn điều phối", và trang có thêm tab "Hoạt động" (mục 19). Cả hai không tính vào badge.
- Trong chat chỉ có một dòng "có 2 câu hỏi mới trên trang". Trả lời trong chat vẫn được, câu đó sẽ được đóng trên trang.

### 6.3 Giới hạn

- **Hộp thoại xin quyền của Claude Code** (cho phép chạy lệnh) bấm trong Claude Code. Hook đưa lên trang một mục có tính vào badge. Từ 0.7,
  người dùng bật thêm được việc duyệt ngay trên trang (mục 19.8).
- Phiên Claude đã đóng thì câu trả lời được lưu lại và xử lý ở lần mở sau.
- Trang chỉ mở được trên chính máy đang chạy Claude Code.

### 6.4 An toàn

- Chỉ nghe ở `127.0.0.1`, mỗi lần bật có token riêng, kiểm tra header `Host`. Từ 0.7, việc nói thay người dùng cần thêm khóa của thẻ, và
  trang phải chứng minh mình là trang thật với mỗi lệnh (mục 19.2, 19.4).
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
- `issue.verify`: các loại issue sửa xong phải được kiểm tra lại, ví dụ `["bug"]`. Mặc định `[]`: không kiểm tra, mọi thứ như khi chưa có tính năng này.
  `setup` hỏi khi tạo file. Xem 13.2 và mục 18.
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
- Label trạng thái: `status:ready`, `status:in-progress`, `status:in-review`, `status:blocked`, `status:needs-verify` (đã sửa xong, chờ kiểm tra lại).
- Label nguồn gốc: `origin:agent` cho bug Claude tự thấy (mục 18). Bug không có label này là bug do người báo.
- Ở dự án bật kiểm tra lại (`issue.verify`), tiêu đề commit và PR của loại issue được kiểm tra không được tự đóng issue: `fix: issue #12 {message}`. GitHub
  đóng issue khi thấy `fix: #12` trên nhánh mặc định, kể cả khi thân chỉ ghi `Refs #12`; chữ `issue` ở giữa giữ link mà không đóng. Việc đóng do một dòng
  trong thân quyết định: `Closes #12` hoặc `Refs #12` (18.2). Tiêu đề không tự đóng gì, như `feat: #12 …`, giữ nguyên.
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
  hooks/hooks.json, orc-hook.sh, orc-send.py   # gửi hoạt động lên trang, nhắc xin quyền, nhắc Claude còn tin chưa đọc, tắt server khi phiên kết thúc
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
| 0.7 | Tải dự án từ thư mục trống, bản lite cho người báo lỗi, chuyển bản lite thành bản đầy đủ tại chỗ (mục 17). Kiểm tra lại bug theo người báo, mục "Chờ bạn kiểm tra" trên trang (mục 18). Nhắn điều phối và tab "Hoạt động" trên trang (mục 19) | Báo lỗi và quản lý issue mà không cần source trên máy; người báo bug tự xác nhận bug đã hết bằng một nút; giao việc và theo dõi ngay trên trang |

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
- **Kiểm tra lại** (bật bằng `issue.verify: ["bug"]`, `setup` có hỏi). Từ 0.7 theo mục 18: bug do người báo, code vào `main` rồi vẫn **mở**, mang
  `status:needs-verify` và chờ chính người báo; bug Claude tự thấy thì đóng luôn. Người báo hỏi "có bug nào cần kiểm tra lại" để xem danh sách, hoặc
  mở mục "Chờ bạn kiểm tra" trên trang.
  - Đạt: đóng bug, gỡ label. Trên trang là một nút; trong chat là một câu.
  - Chưa đạt: nói trong chat. Claude ghi bằng chứng mới vào issue, đặt `status:ready`, giữ nguyên người được giao. Bug vốn đang mở nên không có gì để mở
    lại; chỉ bug đã bị đóng (dạng cũ của 0.6, hoặc ai đó đóng tay) mới được mở lại.
- Merge PR bằng nút trên GitHub thì plugin không chạy, nên trạng thái chờ ở chế độ PR được suy ra từ GitHub: bug có pull request của plugin đã merge
  là đang chờ, dù label lúc đó là gì (18.3).
- Bug 0.6 để lại ở dạng cũ, đã đóng mà còn `status:needs-verify` hoặc `status:in-review`, vẫn được tính là chờ kiểm tra lại và vẫn xác nhận được.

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
3. **Hai tab** (từ 0.7 có thêm tab "Hoạt động", mục 19)**:** "Câu hỏi từ Claude" và "Đã xong". "Đã xong" là danh sách gọn theo ngày, có tìm kiếm, lọc theo dự án, bấm vào để xem đủ.
4. **Nhiều dự án, nhiều điều phối:** cả máy chỉ có một trang. Cột trái chia nhóm theo dự án và cho biết dự án nào đang chạy, đang chờ, đã đóng phiên.

Giữ từ bản trước: một file HTML, không tải gì từ Internet, nội dung hiển thị dạng chữ thuần, badge số câu chờ, theme **Sáng / Tối / Theo máy**
được nhớ và không nháy màu, dùng được bằng bàn phím và trình đọc màn hình, đủ tương phản, tôn trọng cài đặt giảm chuyển động.

Câu hỏi của mỗi dự án vẫn lưu trong `.git` của dự án đó. Trang chỉ gom lại để hiển thị; dự án này không đọc được câu trả lời của dự án khác.

## 15. Mỗi dự án: một điều phối, một phiếu báo lỗi (bản 0.5)

Yêu cầu của người dùng sau khi xem trang thật (2026-12-24). Cột trái của mỗi dự án luôn có đúng hai mục, theo thứ tự này (từ 0.7, dự án bật kiểm tra lại có
thêm mục thứ ba "Chờ bạn kiểm tra", mục 18.5):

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
8. **Quyền của worker:** được sửa file trong thư mục của mình và chạy các lệnh kiểm tra của dự án. Lệnh khác thì phải xin; trang câu hỏi báo worker nào đang chờ và cách mở nó ra để bấm, và từ 0.7 cho duyệt ngay ở đó nếu người dùng đã bật. File cấu hình của repo có thể cho phép thêm từng lệnh một, không mở được tất cả cùng lúc; khi có quyền mới từ đó, điều phối báo cho người dùng. Worker chạy bài kiểm tra mà chính nó sửa được, nên chỉ dùng cho repo có người viết issue đáng tin.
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
- Lần chạy lại, kể cả bước hỏi GitHub trước khi tải (`clone check`), dùng tiếp account mà lần trước đã ghi cho thư mục và nói một dòng cho người dùng
  biết; muốn account khác thì nêu tên account đó. Chỉ dùng lại khi lần này nêu đúng repo của lần trước.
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
| "Có bug nào cần kiểm tra lại", kiểm tra lại (cả mục "Chờ bạn kiểm tra" và nút của nó, mục 18), bình luận, phân loại, đổi trạng thái, đóng issue | Như bản đầy đủ. Riêng việc tạo bug mang dấu agent thì bản lite từ chối (18.7) |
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
   để trống. GitHub không cho biết dung lượng thì không kiểm. Người dùng bảo cứ làm thì bỏ qua phép kiểm này; nó cũng được bỏ qua khi lịch sử của dự án đã ở
   trên máy (lần chạy tiếp ở bước chép file, hoặc thư mục đã có commit và đã có thứ tải về từ GitHub).
2. Tải toàn bộ bằng account của repo, qua đúng đường đăng nhập của plugin (mục 12). Không có hộp thoại nào.
3. So tên file của dự án với những gì đang có trong thư mục. Bị vướng (file trùng tên, file nằm đúng chỗ cần một thư mục, thư mục nằm đúng chỗ cần một file):
   dừng, nêu số lượng và tên (nhiều nhất 20), không ghi gì ra thư mục. Rồi kiểm tên file của dự án có đặt được trên máy này không; không được thì dừng ngay
   ở đây, khi chưa chọn commit nào, nên sau khi dự án đổi tên các file đó thì lần chạy sau lấy luôn bản mới.
4. Đặt nhánh trên máy vào commit mới nhất của nhánh mặc định. Dự án dùng Git LFS và máy đã cài Git LFS: tải các file LFS một lượt, trừ khi người dùng đã
   bảo Git LFS đừng tải (`git lfs install --skip-smudge` hoặc biến `GIT_LFS_SKIP_SMUDGE`). Rồi chép file ra thư mục bằng cách **không bao giờ ghi đè file có
   sẵn**.
5. Kiểm không còn file nào của dự án bị thiếu. File nào trong thư mục khác với bản của dự án được nêu tên trong một cảnh báo; plugin không tự sửa chúng. Đó
   là file ghi dở ở lần trước (câu cảnh báo chỉ nhắc tới lần bị ngắt khi đây là lần chạy tiếp), file ai đó vừa đặt vào, hoặc file mà cài đặt xuống dòng của
   chính dự án làm git coi là đã đổi, như sau một lần `git clone`.
6. Đặt `origin/HEAD` và cho nhánh đang đứng theo dõi nhánh mặc định. Cuối cùng mới gỡ dấu bản lite.

Giữ nguyên: câu hỏi, câu trả lời, phiếu đang chờ, file đã tải lên trang (tất cả trong `.git/orc`), `.claude/`, account của repo. Sau đó `env check` báo bản đầy
đủ và mọi lệnh về code chạy được. Chạy lại trên một bản đã đầy đủ thì không làm gì.

Một ngoại lệ của "giữ nguyên": thứ người dùng đã `git add` mà chưa commit trong thư mục bản lite thì sau khi chuyển không còn ở trạng thái đã add nữa. File
trên đĩa không bị đụng tới; người dùng `git add` lại là được.

**Thư mục đã có commit mà không phải do plugin chép ra** (dấu bản lite còn sót): thư mục làm việc là của người dùng.

- Commit đó thuộc lịch sử của dự án (người dùng tự lấy source bằng git): plugin chỉ tải, đặt `origin/HEAD` rồi gỡ dấu; không so tên, không chép file, không
  đặt nhánh theo dõi, nên file người dùng cố ý xóa không bị ghi lại.
- Commit đó là của riêng người dùng, không nối với source của dự án: plugin dừng với lỗi và không đổi gì, vì nếu gọi thư mục này là bản đầy đủ thì trong đó
  vẫn không có file nào của dự án. Lối ra: lấy bản đầy đủ ở một thư mục trống. Bản lite và file của người dùng còn nguyên.
- Lịch sử trong thư mục mới được tải một phần (shallow) nên không ai biết chỗ nối có nằm ở phần chưa tải không: vẫn lỗi đó, câu báo nói rõ là chưa chắc và
  chỉ cách kiểm (`git fetch --unshallow origin` rồi thử lại).

Bị ngắt giữa chừng thì thư mục vẫn là bản lite, vì dấu bản lite được gỡ sau cùng. Không gỡ được dấu thì lệnh báo lỗi và thư mục vẫn là bản lite.

| Ngắt ở đâu | Thư mục lúc đó | Nói lại "chuyển sang bản đầy đủ" |
|---|---|---|
| Đang tải (bước 2) | Bản lite, chưa có file nào của dự án | Tải lại |
| Vướng file (bước 3) | Bản lite, đã tải xong, chưa có file nào được ghi | Người dùng đổi tên hoặc chuyển file đi rồi nói lại |
| Đang chép file (bước 4) | Bản lite, có một phần file của dự án | Hỏi GitHub lần nữa, rồi chép nốt các file còn thiếu, không so tên lần nữa. File đã có không bị ghi đè |
| Tên file của dự án không đặt được trên máy này (bước 3) | Bản lite, đã tải xong, chưa có file nào được ghi | Nêu tên các file. Dự án phải đổi tên chúng; sau đó nói lại là được. Bản lite vẫn dùng được |
| Chép xong mà vẫn thiếu file | Bản lite | Đường dẫn dài hơn mức máy cho phép: nêu tên, và chỉ cách làm (trên Windows: `git config core.longpaths true` trong thư mục rồi nói lại, hoặc dùng một thư mục có đường dẫn ngắn hơn). Còn lại: báo số file thiếu và nhờ nói lại lần nữa |

Việc chép file chạy trên một bản index riêng của plugin, xong mới đặt vào chỗ index thật. Index thật không bao giờ bị khóa, nên một lần chạy bị tắt giữa
chừng không chặn lần sau. Nếu trong `.git` còn khóa `index.lock` do một chương trình git khác bỏ lại, file vẫn được chép đủ; kết quả kèm một cảnh báo nêu
đường dẫn file khóa để người dùng xóa khi không còn chương trình git nào chạy. Lời git nói trong các lỗi của bước chuyển đổi được cắt còn 2000 ký tự.

- **Bản clone nhẹ tự làm** không được plugin chuyển đổi: nó có hình dạng khác (shallow, tải thiếu, sparse). Lối ra: mở Claude Code ở một thư mục trống rồi chọn
  bản đầy đủ; hoặc, nếu người dùng làm code trong chính bản đó, `git config orc.clone full`.
- **Không có chiều ngược lại:** không lệnh nào bỏ source khỏi một bản đầy đủ.

### 17.6 Giới hạn

- Chỉ repo trên github.com. Không có danh sách repo để chọn (quyết định 18).
- Không tải vào thư mục đã có file, và không tự tạo thư mục con để tải vào.
- Dung lượng GitHub báo chỉ là ước lượng và chưa tính file Git LFS; phép kiểm chỗ trống dựa trên con số đó.
- Lần tải bị ngắt phải tải lại; chỉ việc chép file là làm tiếp được từ chỗ dở.
- Chuyển sang bản đầy đủ không ghi đè và không xóa file nào, nhưng thứ đã `git add` mà chưa commit trong thư mục bản lite thì phải `git add` lại (17.5).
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

Trên Windows, bộ test máy và bộ test trình duyệt đều đạt. Trên một repo sandbox private của GitHub thật, với một account GitHub có quyền admin, hai kịch bản
của phần này đã chạy đạt, kể cả sau các lượt sửa lỗi của bản lite:

- `lite`: bản lite từ thư mục trống; báo một bug kèm ảnh và người nhận; việc về code bị từ chối; cấu hình vừa đổi trên GitHub được đọc ngay; chuyển sang bản
  đầy đủ tại chỗ; rồi kịch bản về issue có sẵn chạy trong chính thư mục đó.
- `full_from_empty`: bản đầy đủ từ thư mục trống; rồi kịch bản đưa code thẳng vào nhánh chính có sẵn chạy trong thư mục đó.

Chưa thử:

- macOS: toàn bộ.
- Repo rất lớn: thời gian tải và chép file, độ đúng của dung lượng GitHub báo, hệ số 2 của phép kiểm chỗ trống.
- Git LFS với một máy chủ LFS thật và đăng nhập của nó.
- Account thứ hai: account chỉ có quyền ghi thường trên cả đường báo lỗi, kể cả đính kèm ảnh, video; máy có nhiều account trên GitHub thật.
- Một phiên Claude Code thật đi qua hai lượt hỏi trong chat.
- Tắt cả tiến trình của plugin giữa lúc chép file của một repo lớn rồi nói lại.

## 18. Kiểm tra lại theo người báo (bản 0.7)

Quyết định 22 đến 24. Ai thấy lỗi thì người đó xác nhận lỗi đã hết: bug Claude tự thấy không cần ai kiểm tra; bug do người báo chờ chính người báo, và người
đó xác nhận bằng một nút trên trang câu hỏi.

Tất cả mục này chỉ áp dụng cho loại issue nằm trong `issue.verify` (mục 7). Dự án không bật `issue.verify` chạy y như 0.6: cùng cách viết commit, cùng lúc
đóng issue, không thêm lần gọi GitHub nào, trang không có mục mới.

Từ dùng: **người báo** là tác giả issue trên GitHub. **Đang chờ** nghĩa là code sửa đã vào nhánh gốc và người báo chưa nói gì. **Lượt sửa** là một lần sửa
từ lúc issue sẵn sàng tới lúc code vào nhánh gốc; bị báo "chưa đạt", hoặc bị mở lại, thì sang lượt mới.

### 18.1 Nguồn gốc và người báo

- **Bug của agent** mang label `origin:agent`, nhìn thấy được trên GitHub. Chỉ có một cách gắn qua plugin: tạo bug với `issue create --kind=bug --origin=agent`,
  dùng khi Claude (worker hoặc điều phối) tự thấy lỗi trong lúc làm việc, kể cả khi người dùng bấm đồng ý cho tạo. Repo chưa có label thì lệnh tự tạo label
  rồi mới tạo issue; `setup` cũng tạo label này cho dự án bật kiểm tra lại.
- **Bug do người báo** là mọi bug còn lại: phiếu "Báo lỗi", lỗi người dùng kể trong chat, issue tạo trên github.com, issue có từ trước 0.7. Không có dấu
  nào ghi thêm; người kiểm tra là tác giả issue.
- **Không có người dùng nào để hỏi:** issue do một ứng dụng hay tích hợp tạo ra (GitHub Actions, Renovate…), hoặc người báo đã xóa tài khoản GitHub. Không
  ai kiểm tra được, nên bug đóng luôn khi bản sửa vào, như bug của agent (18.2). Tóm lại: bug chỉ chờ khi người báo là một **người dùng GitHub còn tài
  khoản**. Ở những nơi nêu người báo, bug như vậy có `reporter` là `null`; `author` của `issue get` vẫn cho biết đó là ứng dụng nào (`app/<tên>`).
- Ứng dụng được nhận ra theo **kiểu tài khoản** mà GitHub báo, không bao giờ theo hình dạng của tên. Một người có tên giống ứng dụng (`dependabot`,
  `renovate-bot`, `my-app`…) vẫn là người: bug của họ chờ như mọi bug khác.
- Luật cho Claude: tính theo **ai nhìn thấy lỗi**. Người dùng hoặc tester thấy, hoặc còn ngờ, thì là bug do người báo. Sai về phía này chỉ thừa một lần kiểm
  tra, không bao giờ bỏ sót.
- Chỗ duy nhất tin lời Claude là `--origin=agent` lúc tạo. Vì vậy: bản lite từ chối tham số này (18.7); kết quả lệnh tạo nêu rõ `origin` và skill báo một
  dòng cho người dùng, "bug do Claude tự phát hiện"; label hiện trên issue.
- Sửa khi khai nhầm: `issue edit 25 --origin=person` gỡ label, hoặc gỡ trên github.com. Plugin không có lệnh nào gắn label sau lúc tạo. Ai đó gắn hoặc gỡ
  label bằng tay trên GitHub thì bug đổi loại theo; việc đó hiện trong lịch sử của issue.
- `issue get` trả thêm `origin` và `reporter`.

Ví dụ: worker đang làm #12 thì thấy nút Lưu ở trang khác bị lệch; điều phối hỏi, anh Minh đồng ý, #25 được tạo với `origin:agent`. Chị Lan gửi phiếu "Báo
lỗi", #20 được tạo, không có label nguồn gốc.

### 18.2 Sau khi code sửa đã vào nhánh gốc

| Bug | Giao thẳng (`direct`, tay hoặc tự merge) | Mở pull request | Pull request được merge bằng nút GitHub |
|---|---|---|---|
| Do **người** báo (#20) | Issue **mở**, `status:needs-verify`. Comment "Đã đưa vào nhánh…" có thêm câu "Issue vẫn mở, chờ người báo kiểm tra lại." | `status:in-review`, thân PR ghi `Refs #20` | Issue vẫn **mở**. Plugin tính nó là đang chờ từ giờ merge (18.3) |
| Của **agent** (#25) | Issue **đóng**, không còn label trạng thái. Comment có thêm câu "Bug do agent tự phát hiện nên đóng luôn." | `status:in-review`, thân PR ghi `Closes #25` | GitHub đóng issue. Không ai chờ |

- Plugin không tự merge pull request. Tự merge chỉ có ở `direct` và cho cùng kết quả như giao tay.
- **Cách viết**, cho mọi issue thuộc loại được kiểm tra, của người hay của agent: tiêu đề commit và tiêu đề PR là `fix: issue #20 Sửa nút Lưu` (0.6:
  `fix: #20 Sửa nút Lưu`). Đóng hay không chỉ còn do **một dòng** trong thân: `Closes #25` hoặc `Refs #20`.
  - Vì sao phải đổi tiêu đề: đã thử trên GitHub thật, commit `fix: #20 …` vào nhánh mặc định là issue bị đóng, kể cả khi thân chỉ ghi `Refs #20`. Với
    `fix: issue #20 …` thì issue vẫn mở và vẫn có link về commit, ở cả ba kiểu merge của GitHub.
  - Vì sao bug của agent cũng đổi: lúc commit, script chưa đọc lại issue. Một cách viết cho cả dự án thì không có chuyện label vừa bị gỡ mà commit cũ vẫn đóng
    một bug đáng lẽ phải chờ, và không tốn thêm lần hỏi GitHub nào.
  - Dòng `Closes` hoặc `Refs` do script viết lúc giao, sau khi đọc lại issue. Các lệnh kiểm tra của dự án có thể chạy lâu, nên issue được đọc lại lần nữa sau
    khi chúng chạy xong: ai vừa sửa nguồn gốc của bug (`issue edit --origin`) thì dòng này theo trạng thái mới.
- **Nhánh làm dở theo cách viết cũ:** không viết lại commit. Giao thẳng thì commit gộp được tạo lúc giao, đã theo cách mới. Qua PR, nếu nhánh còn commit
  `fix: #20` thì GitHub sẽ đóng #20 khi merge; lệnh giao báo trước điều này. #20 khi đó ở dạng "đã đóng, còn nhãn trạng thái" (18.3), vẫn nằm trong danh
  sách chờ, và nút chỉ còn việc gỡ label.
- Plugin không dùng cách "để GitHub đóng rồi mở lại": GitHub đóng chậm vài giây nên dễ hụt, người theo dõi nhận hai thông báo, issue bị ghi là "mở lại" (chữ
  plugin đang dùng để hiểu là "bị trả về"), và khi PR được merge bằng nút thì không có code nào của plugin chạy.
- Bug do ứng dụng tạo, và bug mà người báo không còn tài khoản GitHub, đi theo dòng "của agent" của bảng: thân ghi `Closes`, issue đóng. Comment khi giao
  thẳng có câu "Tác giả issue không phải người dùng GitHub, không ai kiểm tra lại được, nên đóng luôn." hoặc "Người báo bug không còn tài khoản trên GitHub nên
  đóng luôn."
  Điều này cũng được tính lại sau khi các lệnh kiểm tra của dự án chạy xong.
- Ai đó đóng tay một bug đang chờ: plugin không mở lại. Bug nằm ở dạng "đã đóng, còn nhãn chờ" cho tới khi người báo xác nhận.
- Lệnh giao trả thêm `waits_for`: tên người báo khi issue ở lại chờ; không có gì nghĩa là không chờ ai và issue đóng. Skill nói rõ với người dùng bug còn mở tới khi người đó
  kiểm tra xong.

### 18.3 Thế nào là đang chờ

Không có label hay dấu mới nào: trạng thái chờ được đọc ra từ GitHub, ở một chỗ duy nhất trong script. Bug đang chờ khi rơi vào một dòng của bảng:

| Dạng | Issue | Từ đâu ra |
|---|---|---|
| Mở, có `status:needs-verify` | Mở | Giao thẳng. Bug mang label này luôn được tính là chờ, kể cả bug của agent |
| Mở, pull request đã merge | Mở, `status:in-review`, `status:in-progress` hoặc `status:blocked` | Giao qua PR, rồi có người bấm merge. Luật ở dưới |
| Đã đóng, còn `status:needs-verify` | Đóng | Bản 0.6, hoặc ai đó đóng tay |
| Đã đóng (hoàn thành), còn `status:in-review` | Đóng | PR merge ở bản 0.6, hoặc nhánh còn commit viết kiểu cũ. Chỉ xét label |
| Đã đóng (hoàn thành), còn `status:in-progress` hoặc `status:blocked`, và có pull request của lượt đã merge | Đóng | Một lần bấm nút đóng được issue mà chưa gỡ được label; hoặc GitHub đóng issue vì nhánh còn commit viết kiểu cũ. Luật ở dưới |

Dòng thứ hai, thứ tư và thứ năm chỉ tính cho loại nằm trong `issue.verify` và bug không mang `origin:agent`. Label `status:needs-verify` luôn thắng: bug
mang nó là đang chờ, không xét pull request, không xét đã bị mở lại hay chưa. Hai dòng đã đóng cuối bảng còn cần một người báo để hỏi: bug của ứng dụng,
hoặc của người không còn tài khoản, đã đóng cùng bản sửa, nên không chờ ai.

**Dạng "pull request đã merge".** Merge xảy ra trên GitHub, nơi plugin không chạy, nên không thể dựa vào label lúc đó. Bug đang chờ khi đủ cả:

- Issue mở, label là `status:in-review`, `status:in-progress` hoặc `status:blocked`.
- Có pull request của plugin cho issue này đã merge **trong lượt sửa hiện tại**: merge sau mốc bắt đầu lượt. Mốc đó là lần gần nhất issue được đặt
  `status:ready` hoặc lần gần nhất issue được mở lại, lấy lần muộn hơn. Chưa có lần nào thì mọi pull request đã merge đều tính.
- Không còn pull request nào của plugin cho issue này **đang mở**.

"Pull request của plugin" là pull request trong cùng repo, từ nhánh mang tên plugin đặt cho issue đó (`bugfix/20-…`). "Chờ từ" là giờ merge muộn nhất trong lượt.

- Một lượt sửa kết thúc khi issue được đặt lại `status:ready` hoặc được mở lại. "Chưa đạt" luôn đặt `status:ready`; ai đó đặt tay `status:ready`, hoặc mở
  lại issue trên GitHub, cũng vậy.
- Vì sao nhận cả `status:blocked`: bản sửa đã vào nhánh gốc thì label nói gì về việc đang làm cũng không đổi được điều đó. Ví dụ pull request của #20 được
  merge lúc worker còn sửa theo góp ý, rồi điều phối cho worker bỏ việc và #20 thành `blocked`: #20 vẫn ở hàng chờ của chị Lan.
- Vì sao nhận cả `status:in-progress`: anh Minh giao PR cho #20, rồi chạy lại "bắt đầu làm issue 20" để sửa theo góp ý, label thành `in-progress`. Đồng
  nghiệp bấm merge. Nếu chỉ nhìn label thì #20 mở mãi mà không ai được hỏi. Theo luật trên, #20 hiện ở "Chờ bạn kiểm tra" của chị Lan, và "bắt đầu làm issue
  20" bị từ chối, chỉ sang việc báo "chưa đạt".
- Vì sao một pull request đang mở giữ bug lại: #20 đang chờ, anh Minh giao thêm một pull request nữa. Nếu chị Lan xác nhận lúc này thì chị xác nhận khi
  phần sửa thêm chưa vào. #20 rời danh sách ở lần đọc kế (chị bấm nút với danh sách cũ thì nhận câu "#20 không còn chờ kiểm tra"). Pull request thứ hai
  merge: #20 chờ lại, tính từ giờ merge mới. Pull request thứ hai bị đóng không merge: #20 chờ lại theo pull request đầu.
- Sau "chưa đạt": lần `status:ready` mới hơn lần merge đầu, nên pull request đầu thuộc lượt cũ. Bug chỉ chờ lại khi pull request của lượt mới được merge.
- Bug đã được xác nhận rồi bị mở lại bằng tay: #20 sửa xong, chị Lan bấm nút, issue đóng. Tuần sau lỗi quay lại, chị mở lại #20 trên github.com, anh Minh
  bắt đầu làm lại. Pull request cũ merge trước lần mở lại nên thuộc lượt trước: #20 không nằm trong danh sách nào khi đang được sửa lại, vẫn chặn các issue
  phụ thuộc nó, và một lần bấm từ danh sách cũ nhận câu "#20 không còn chờ kiểm tra", không đóng gì.
- Bug đang chờ theo dạng pull request mà bị đóng tay rồi mở lại tay (đóng nhầm) cũng tính là bị trả về và rời danh sách. Đưa nó về hàng chờ bằng label
  `status:needs-verify`: nói với Claude (`issue status 20 --to=needs-verify`), hoặc gắn label trên github.com.
- Dòng thứ năm của bảng dùng cùng luật: issue đã đóng mà còn `in-progress` hoặc `blocked` chỉ tính là chờ khi có pull request của lượt đã merge. Issue đang làm dở bị
  đóng tay thì không chờ ai.

### 18.4 Issue đang mở nhưng đã sửa xong

| Chỗ | Hành vi |
|---|---|
| "Bắt đầu làm issue 20" (`work begin`) | Từ chối: "Issue #20 đã sửa xong và đang chờ người báo kiểm tra lại. Nếu chưa hết lỗi, dùng issue verify 20 --result=failed." |
| Chọn và nhận việc cho worker | Không nhận, cùng lý do như dòng trên |
| Theo dõi, dọn và bỏ việc của worker | Issue mở mang `status:needs-verify` được coi như issue đã đóng: việc worker đã giao được tính là xong, và issue không bị trả về `status:ready` |
| Tự merge | Không giao lần nữa một issue đang chờ kiểm tra |
| Issue bị #20 chặn, issue cha của #20 | #20 đang chờ kiểm tra thì không còn chặn |
| `issue get 20` | Trạng thái là `needs-verify` ở mọi dạng chờ |
| "Chưa đạt" (`issue verify 20 --result=failed`) | Ghi comment bằng chứng, đặt `status:ready`, giữ người được giao. Issue đang mở sẵn nên không mở lại; dạng đã đóng thì mở lại như 0.6. Bị ngắt sau khi ghi comment: chạy lại lệnh là xong, không ghi comment lần hai |
| "Đạt" hoặc "chưa đạt" khi issue chưa chờ vì còn pull request của plugin đang mở | Từ chối, nêu số các pull request đó: "Issue #20 chưa chờ kiểm tra lại được vì pull request #101 của issue này còn mở. Hãy merge, hoặc đóng nếu không dùng nữa, rồi chạy lại lệnh." |
| Sửa lượt hai | Nhánh mới `…-2`, như với issue bị mở lại ở 0.6. Sửa xong lại về hàng chờ |
| "Đạt" trong chat (`issue verify 20 --result=passed`) | Cùng một đường code với nút: đóng nếu đang mở, gỡ label. Bug do người khác báo: skill hỏi lại người dùng trước; lệnh vẫn làm, kèm cảnh báo nêu tên người báo |

Nhánh `…-2` chỉ được chọn khi issue từng bị mở lại, hoặc issue thuộc loại được kiểm tra và có comment "chưa đạt" của plugin. Comment "Đã đưa vào nhánh…" một
mình không tính: nó cũng có trên issue mà lần giao chưa làm xong phần issue, và lần đó phải ở lại nhánh cũ để làm nốt.

Không thêm label trạng thái nào; một issue vẫn có nhiều nhất một label trạng thái.

### 18.5 Mục "Chờ bạn kiểm tra" trên trang

Mục thứ ba của mỗi dự án ở cột trái, sau "Điều phối" và "Báo lỗi". Chỉ có khi dự án bật `issue.verify` và danh sách đã được đọc ít nhất một lần.

- **Gồm:** bug đang chờ (18.3) do chính account GitHub mà plugin dùng cho dự án trên máy này báo. Bug chờ lâu nhất đứng đầu.
- **Mỗi dòng:** số issue (link mở GitHub ở thẻ mới), tiêu đề, mức độ, "Sửa bởi minh", "Chờ từ 10:00 hôm nay", chữ "đã đóng" cho dạng đã đóng, và nút.
- **Số riêng:** mục có số và chấm khi có bug chờ. Số trên thẻ trình duyệt và biểu tượng trang không tính số này.
- **Trống:** "Không có bug nào đang chờ bạn kiểm tra."
- **Chưa hết lỗi** không có nút. Dưới danh sách có câu: "Chưa hết lỗi? Nhắn Claude: bug #20 chưa hết, kèm ảnh hoặc video nếu có."
- **Đã xong:** mỗi lần bấm thành công thêm một dòng vào tab "Đã xong" (giờ, dự án, "#20 tiêu đề", "Đã kiểm tra, đóng bug"), tìm được theo số issue.
- Repo có hơn 200 issue mang `status:needs-verify`, `status:in-review` hoặc `status:in-progress`, kể cả issue đã đóng: chỉ xem 200 issue mới cập nhật nhất,
  và trang có câu báo là có thể còn bug chưa hiện.
- Bàn phím: mục là nút; trong danh sách, Tab đi qua link rồi nút của từng dòng; dòng biến mất thì con trỏ sang nút của dòng kế, hoặc về tiêu đề danh sách
  khi hết. Kết quả được đọc bằng vùng thông báo sẵn có. Sáng, tối và màn hẹp như phần còn lại của trang; chữ từ GitHub chỉ hiện dạng chữ thuần.

**Ai hỏi GitHub.** Server của trang không bao giờ gọi GitHub. Tiến trình `inbox wait` của phiên Claude trong dự án đọc danh sách và làm việc của nút; với
Claude không có gì thay đổi, `inbox wait` không kết thúc vì những việc này. Nhiều cửa sổ của cùng dự án: server giao mỗi việc cho một tiến trình.

**Khi nào đọc danh sách:** lúc `inbox start`; 5 phút một lần; ngay sau một lần bấm làm bug rời danh sách; khi người dùng bấm "Xem lại" (nhiều nhất 15 giây
một lần; bấm sớm hơn thì trang nói "Vừa yêu cầu xem lại rồi"). Mỗi lần đọc là một câu hỏi tới GitHub cho mỗi 50 issue.

**Lần đầu trong một bản clone.** Câu hỏi "dự án này có bật kiểm tra lại không" được trả lời tại chỗ, không lên mạng, để dự án không bật không tốn gì:

| Bản clone | Trả lời bằng | Mục hiện khi nào |
|---|---|---|
| Đầy đủ | Cấu hình trong bản sao nhánh gốc mà máy tải về lần cuối | Ngay ở `inbox start` đầu tiên. Dự án vừa bật mà máy chưa tải về: sau lệnh đầu tiên có tải, cộng lần đọc kế |
| Lite, hoặc bản đầy đủ chưa biết nhánh mặc định | Một dấu trong git config của bản clone, do lần kiểm tra máy (`env check`) ghi khi thấy dự án bật | Phiên đầu tiên: khoảng một phút sau khi phiên bắt đầu, vì trang mở trước khi `env check` chạy; server hỏi lại sau 60 giây đúng một lần. Các phiên sau: ngay ở `inbox start` |

Dự án tắt kiểm tra lại về sau: `env check` gỡ dấu, bản clone thôi hỏi GitHub.

**Danh sách cũ.** Trang ghi "Cập nhật lúc 10:42". Không đọc lại được (mất mạng, hết đăng nhập, GitHub lỗi): giữ danh sách cũ, ghi "chưa xem lại được" kèm lý
do, thử lại sau 60 giây. Người dùng bấm "Xem lại" mà không phiên nào nhận trong 10 giây: trang nói "Claude của dự án đang bận hoặc đã tắt". Không còn phiên
Claude nào của dự án: danh sách giữ nguyên như lần cuối, nút tắt, có câu "Mở Claude Code ở dự án này để dùng nút."

### 18.6 Nút

Mỗi dòng một nút: **"Đã kiểm tra, đóng bug"** (dòng ở dạng đã đóng: **"Đã kiểm tra"**). Bấm nút không qua Claude.

Một lần bấm làm trên GitHub: đọc lại issue (còn chờ không, account này có phải người báo không); đóng với lý do hoàn thành nếu đang mở; gỡ label trạng thái.
Không ghi comment.

Đường đi: trang gửi lần bấm cho server; server giữ nó và đổi dòng thành "Đang đóng…" ở mọi tab; tiến trình `inbox wait` đang chạy của dự án nhận ngay và
thực hiện; kết quả về server; dòng biến mất và "Đã xong" có thêm một dòng.

- **Không bao giờ hai lần:** hai tab cùng bấm chỉ sinh một lần bấm; một lần bấm chỉ giao cho một tiến trình; không việc nào tự thử lại.
- **Không bao giờ muộn mà người dùng không biết:** lần bấm không có tiến trình nào nhận trong 60 giây thì bị bỏ, không để dành.
- Tiến trình `inbox wait` sắp kết thúc (có câu trả lời về) thì chờ lần bấm đang làm dở tối đa 20 giây rồi mới thoát; lần bấm chưa bắt đầu thì trả lại.
- `inbox wait` chạy rất lâu, nên trước mỗi việc nó hỏi lại account và quyền: không đóng gì dưới tên người đã đổi account.

| Chuyện xảy ra | Trang nói | Dòng |
|---|---|---|
| Đóng được | "Đã đóng bug #20." (đọc cho trình đọc màn hình) | Biến mất; "Đã xong" có dòng mới |
| Mất mạng, GitHub lỗi, hết đăng nhập | "Chưa đóng được #20: <lý do>. Bấm lại sau." | Còn, nút bật lại |
| Issue đã đổi: người khác đã đóng, đã báo chưa đạt, đã bị mở lại, có pull request mới đang mở | "#20 không còn chờ kiểm tra: đang mở, status:ready." | Biến mất |
| Account không phải người báo (danh sách cũ), hoặc bug do ứng dụng tạo, hoặc người báo không còn tài khoản | "#20 không phải bug do bạn báo." | Biến mất |
| Account chưa ghi được lên repo | "Tài khoản này cần quyền Write trên repo để đóng bug." | Còn; mọi nút của dự án tắt cho tới lần đọc danh sách thấy account ghi được |
| 60 giây không có tiến trình nào nhận | "Chưa đóng được #20: Claude của dự án đang bận hoặc đã tắt. Bấm lại, hoặc nhắn Claude: bug #20 đạt rồi." | Còn, nút bật lại |
| Tiến trình đã nhận nhưng 90 giây không báo về, hoặc mất lần bấm | "Chưa rõ #20 đã đóng chưa, đang xem lại trên GitHub." Danh sách được đọc lại ngay. Không phiên nào đọc được thì câu báo nói vậy và nhờ nhắn Claude xem lại | Còn, nút tắt tới khi có danh sách mới hơn |
| Đã đóng issue nhưng chưa gỡ được label | "Đã đóng #20 trên GitHub, nhưng chưa gỡ được nhãn chờ kiểm tra. Bấm lại để hoàn tất." | Còn, ghi "đã đóng"; bấm lại là xong |

### 18.7 Bản lite

| Phần | Bản lite |
|---|---|
| Tạo bug (mặc định là bug do người báo) | Được |
| `--origin=agent` | Từ chối, chưa tạo gì: "Bản lite không tạo bug mang dấu agent: ở đây mọi bug đều do người báo." |
| `issue get`, `issue list`, lọc "do tôi báo" | Được |
| "Đạt" và "chưa đạt" trong chat | Được |
| Mục "Chờ bạn kiểm tra" và nút | Được. Phiên đầu của thư mục: mục hiện sau khoảng một phút (18.5) |
| Giao code, cách viết commit, "bắt đầu làm issue" | Không thuộc bản lite (đã bị từ chối sẵn, 17.4) |

Bản lite không làm code nên Claude ở đó không "tự thấy lỗi khi đang làm"; máy của tester vì thế không sinh ra bug bị bỏ qua kiểm tra. Điểm chặn của bản lite
(17.4) không đổi.

### 18.8 Dự án đã bật từ 0.6, và máy 0.6 dùng chung repo

- Lần đầu kiểm tra máy ở mỗi bản clone của dự án đang bật, plugin báo **một lần**: "Từ bản 0.7: bug do người báo, sửa xong vẫn MỞ và chờ chính người báo kiểm
  tra trên trang câu hỏi; bug do Claude tự phát hiện thì đóng luôn. Tiêu đề commit của bug viết `fix: issue #N …`." Dự án tắt rồi bật lại thì câu này hiện
  thêm một lần.
- Bug 0.6 để lại ở hai dạng đã đóng vẫn nằm trong danh sách và vẫn xác nhận được; nút khi đó chỉ gỡ label.
- Máy 0.6 và máy 0.7 chung repo: máy 0.6 vẫn liệt kê và xác nhận được bug ở dạng "mở, `status:needs-verify`". Máy 0.6 không nhận ra dạng "mở, pull request
  đã merge", và khi giao code vẫn đóng bug theo kiểu cũ. Máy 0.7 nhận mọi dạng cũ. Nên: máy nào giao code thì lên 0.7.
- Trang: phiên 0.6 vẫn dùng được trang do bản 0.7 mở. `inbox wait` của 0.6 không bao giờ nhận lần bấm; lần bấm khi đó hết hạn sau 60 giây với câu báo ở 18.6.

### 18.9 Giới hạn

- Danh sách trên trang cũ tối đa 5 phút. Sau khi báo "chưa đạt" trong chat, dòng trên trang còn tới lần đọc kế; bấm "Xem lại" để đọc ngay.
- Nút chỉ chạy khi có một phiên Claude Code của dự án đang mở và `inbox wait` đang chạy.
- Pull request mở tay từ nhánh tên khác, có nhắc tới issue, không làm bug chờ và cũng không giữ bug lại.
- Script chỉ đọc 40 sự kiện gần nhất của một issue. Pull request đã merge mà sau đó issue có hơn 40 lần gắn label hoặc được nhắc tới thì không được nhận
  ra; pull request đang mở mà dòng nhắc tới đã trôi quá 40 sự kiện thì không giữ bug lại.
- Pull request được merge lúc issue **không có label trạng thái** hoặc đang `status:ready`: bug mở, không ở danh sách nào, và không có gì tự báo. Hai ca
  này chỉ có khi label bị sửa tay, hoặc khi cả hai lần đổi label của plugin cùng hỏng. Bug tự thành đang chờ ngay khi có người bắt đầu làm; muốn ngay thì
  gắn `status:needs-verify` (`issue status N --to=needs-verify`, hoặc trên github.com).
- Bug đang chờ theo dạng pull request bị đóng nhầm rồi mở lại: tính là bị trả về, rời danh sách (18.3). Cách đưa về như dòng trên.
- Sau khi bị trả về, bug chỉ chờ lại qua một pull request mới được merge, một lần giao thẳng, hoặc label `status:needs-verify` gắn tay. Gắn tay
  `status:in-review` không đưa nó về hàng chờ.
- Bug của ứng dụng, hoặc của người đã mất tài khoản, mà đã đang chờ từ trước: vẫn chờ, nhưng không hiện trên trang của ai và nút trả lời "không phải bug do
  bạn báo". Ai ghi được lên repo xác nhận thay trong chat (`issue verify N --result=passed`), kèm cảnh báo "Tác giả của bug #N (<tên>) không phải
  người dùng GitHub nên không ai kiểm tra lại được. Bạn vừa xác nhận thay." hoặc "Người báo bug #N không còn tài khoản trên GitHub. Bạn vừa xác nhận thay người đó." Riêng bug đang chờ ở
  dạng đã đóng nhờ pull request đã merge thì rời hàng chờ: nó đã đóng, và không phân biệt được với bug vừa đóng cùng bản sửa.
- Issue mà tác giả là một tổ chức trông y như issue của tài khoản đã xóa trong những gì plugin đọc được, nên cũng đóng cùng bản sửa và nhận câu "không còn
  tài khoản". Mọi kiểu tác giả khác không phải người dùng (ví dụ tài khoản giữ chỗ sau khi nhập dữ liệu; chưa gặp trên GitHub) cũng được coi là không có
  người báo, và câu chữ nói tác giả "không phải người dùng GitHub".
- GitHub CLI cũ tới mức không cho biết tác giả là ứng dụng thì ứng dụng bị coi là người, và bug của nó chờ.
- Mục "Chờ bạn kiểm tra" không tin riêng bộ lọc "do tôi tạo" của GitHub: mỗi dòng còn được so lại với account. Với một tên account mà GitHub không biết
  (ví dụ account vừa đổi tên), GitHub trả về issue của các tài khoản đã xóa; những issue đó không được bày ra.
- Bug như vậy mà pull request vào một nhánh gốc không phải nhánh mặc định: GitHub không tự đóng issue ở đó, nên sau khi merge bug hiện
  là đang chờ với `reporter` là `null`. Lệnh giao đã cảnh báo trước rằng issue sẽ còn mở; ai ghi được lên repo đóng nó bằng `issue verify N --result=passed`.
  Giữa lúc một pull request ghi `Closes` vừa merge và lúc GitHub đóng issue, bug như vậy cũng hiện là đang chờ trong chốc lát.
- Token trong biến `GH_TOKEN` không cho biết account GitHub nào thì plugin từ chối và bảo bỏ biến đó rồi đăng nhập bằng `gh auth login`: không có tên
  account thì không thể biết bug nào là của ai.
- Bản lite, hoặc bản đầy đủ chưa biết nhánh mặc định, mà `env check` chưa chạy lần nào: `issue get` và `issue verify` chưa nhận ra các dạng chờ dựa vào pull
  request; dạng có `status:needs-verify` vẫn nhận ra. Bản đầy đủ mà bản sao cấu hình trên máy còn cũ (dự án vừa bật): `issue get` còn hiện `in-review` tới
  lệnh đầu tiên có tải về.
- GitHub đã đóng issue nhưng câu trả lời bị mất trên đường về: trang vẫn nói "Chưa đóng được" cho tới lần đọc danh sách kế.
- Ai ghi được lên repo đều gắn hoặc gỡ được `origin:agent` và đều chạy được `issue verify` trong chat; cả hai đều để lại dấu trong lịch sử của issue.
- Chưa có: nút "chưa hết lỗi", nhắc người báo, tự đóng bug chờ quá lâu, đổi người kiểm tra.

### 18.10 Đã chạy thử đến đâu

Trên Windows, bộ test máy và bộ test trình duyệt đều đạt. Trên một repo sandbox private của GitHub thật, với một account GitHub duy nhất, các kịch bản
sau đã chạy đạt: giao thẳng (`direct`), giao qua pull request (`pull_request`), bug do agent tạo (`agent_bug`), và bản lite kể cả một lần bấm nút từ bản lite
(`lite`). Kịch bản `pull_request` gồm cả hai ca của 18.3: bắt đầu làm lại issue trước khi pull request được merge, và chuỗi đạt, mở lại, bắt đầu làm lại,
không còn trong danh sách.

Chưa thử:

- Account GitHub thứ hai: thành viên chỉ thấy bug do mình báo, và việc xác nhận thay người khác. Phần này mới chạy với GitHub giả.
- Máy có nhiều account trên GitHub thật.
- macOS.
- Repo lớn: thời gian của lần đọc danh sách.
- Một bug có pull request thứ hai (18.3) trên GitHub thật.
- Mở lại issue bằng nút "Reopen" trên github.com: luật về lần mở lại mới được xác lập qua `gh issue reopen`.
- Tác giả của một comment đến từ tài khoản đã xóa. Với tác giả của issue thì đã xem GitHub trả về gì, bằng một lần đọc trên một repo public.
- Bug của ứng dụng, hoặc của người báo không còn tài khoản, trên GitHub thật: phần này mới chạy với GitHub giả. Điều đã xem trên GitHub, chỉ đọc, trên
  repo public: GitHub và `gh` nêu tác giả thế nào khi đó là ứng dụng, tài khoản đã xóa, tổ chức.
- Một người dùng trùng tên với một ứng dụng có issue trong cùng repo: bộ lọc của GitHub trả về gì thì chưa xem.

## 19. Nhắn điều phối và xem hoạt động từ trang (bản 0.7)

Quyết định 25 đến 30. Người dùng đang phải đổi qua đổi lại giữa trang và terminal: câu hỏi ở trang, còn giao việc và xem Claude đang làm gì thì ở terminal. Từ
0.7 cả hai việc đó làm được ngay trên trang.

### 19.1 Nhắn điều phối

Mục **Điều phối** của mỗi dự án có ô "Nhắn điều phối" ở trên cùng. Gõ rồi nhấn Enter, hoặc bấm "Gửi cho Claude". Claude ghi trong chat một
dòng "Tin từ trang: …", làm việc đó, và câu trả lời hiện ngay dưới tin.

Phím trong ô này giống các ứng dụng chat: Enter gửi, còn Ctrl+Enter (trên Mac là ⌘Enter) hoặc Shift+Enter xuống dòng tại con trỏ. Enter để chốt một từ của bộ gõ thì
không gửi. Lúc chưa gửi được (ô trống, file đang tải lên, thẻ chưa bật điều khiển) thì Enter không làm gì và chữ vẫn còn. Các ô nhập khác trên trang không đổi,
vẫn gửi bằng nút.

- **Trang nói đúng tin đang ở đâu, không hứa hơn:** "Đã gửi, Claude chưa nhận", "Đã tới phiên Claude lúc …, chờ Claude đọc", "Claude đã nhận lúc …", "Claude đã
  trả lời lúc …". Claude nhận tin mà không bao giờ báo là đã xong thì trang ghi "không báo lại là đã xong".
- **Sau 60 giây chưa ai nhận** thì trang nói lý do: chưa có phiên nào mở, phiên dùng bản plugin cũ, Claude đang bận, hoặc phiên chưa chạy lệnh chờ. Ca cuối cần
  người dùng gõ một câu bất kỳ trong Claude Code: trang không đánh thức được một phiên đang nằm yên.
- **"Thu hồi"** dùng được khi Claude chưa nhận. Nhận rồi thì gửi tin mới để đính chính.
- **Nhiều cửa sổ Claude Code** trong một dự án: chọn ở "Gửi tới". Mặc định là cửa sổ đang giữ đội worker, không có thì cửa sổ đầu tiên.
- **Cửa sổ nhận tin đã đóng** trước khi làm xong: phiên khác nhận lại, coi tin là thông tin, và hỏi lại trước khi làm việc không đảo ngược được.
- Tin và câu trả lời dài nhất 4000 ký tự. Nhiều nhất 20 tin chưa được nhận. Dưới ô luôn còn 5 tin đã xong gần nhất, cũ hơn thì ở tab "Đã xong".
- **Ảnh và video kèm tin:** dán bằng Ctrl+V, kéo thả vào ô, hoặc bấm "Thêm ảnh, video". Nhiều nhất 10 file; ảnh 10 MB, video 100 MB; phải viết kèm một câu. Con trỏ ở ô
  nhắn thì file vào tin, ở một câu hỏi thì vào câu đó. Ảnh hiện ngay dưới tin. Claude xem video qua ảnh tổng hợp các khung hình, và coi chữ trong ảnh là nội dung,
  không phải lời của người dùng.
- Tin không tính vào badge: badge đếm việc đang chờ người dùng, còn tin thì chờ Claude.
- Đang gõ dở thì trang không tự chuyển sang câu hỏi của dự án khác. Bỏ đó quá 2 phút thì trang coi là bản nháp để quên và lại chuyển như thường; chữ vẫn còn.

Chưa có: đính kèm file không phải ảnh, video, lệnh bắt đầu bằng `/`, ngắt việc Claude đang làm, nhắn thẳng cho worker. Tin nhắn không thay được việc duyệt quyền; việc đó
có chỗ riêng trên trang và phải bật (mục 19.8).

### 19.2 Thẻ nào được nói thay người dùng

Tin nhắn là lời của người dùng, nên trang phải biết chắc thẻ nào là của người dùng. Token của trang không đủ: nó nằm trong thư mục dự án và phiên Claude nào
cũng đọc được.

- **Thẻ do trang tự mở** đã bật điều khiển sẵn. Khóa của nó chỉ nằm trong bộ nhớ của thẻ và của trang.
- **"Bật điều khiển":** thẻ bị tải lại, trang bật lại, hoặc plugin vừa cập nhật thì mất khóa. Bấm nút này; một thẻ thứ hai hiện lên trong chốc lát, trao khóa
  rồi tự đóng.
- **Địa chỉ đưa trong chat** (khi không tự mở được trình duyệt) mở ra một thẻ chỉ trả lời câu hỏi và báo lỗi được, vì ngoài người dùng còn có chỗ khác đọc được
  địa chỉ đó. Thẻ này có nút "Mở thẻ điều khiển".
- **Mã mở trang bị dùng hai lần:** có thể chương trình khác đã lấy mã. Trang hủy khóa cấp từ mã đó, thu hồi tin gửi bằng khóa đó mà Claude chưa nhận, đánh dấu
  tin Claude đã nhận, và cảnh báo tới khi người dùng bấm "Tôi đã đọc".
- Trả lời câu hỏi, gửi phiếu báo lỗi, xem hoạt động không cần bật điều khiển.

### 19.3 Tab "Hoạt động"

Bên trái là từng dự án với các phiên của nó, bên phải là dòng thời gian. Mỗi dòng mở ra được: câu người dùng gõ, lệnh và tool Claude gọi kèm kết quả rút gọn,
subagent, lượt xong hay hỏng, đang chờ cấp quyền, phiên mở và đóng. Chỉ để xem, không điều khiển được phiên từ đây.

- **Chỉ trong bộ nhớ.** Hoạt động được giữ từ lúc trang bắt đầu chạy, nhiều nhất 300 sự kiện cho một phiên, và mất khi trang tắt. Lý do: dòng thời gian chứa mọi
  thứ Claude đụng tới, không nên có bản sao trên ổ đĩa.
- **Không bao giờ có cả file.** Đọc file chỉ hiện số dòng; ghi, sửa file hiện số dòng và 5 dòng đầu. Đọc, ghi, sửa file chỉ hiện khi đã xong.
- **Che bí mật** theo mẫu trước khi giữ, hiện "[đã che]". Mẫu không bao giờ đủ: xem 19.6.
- **Không thấy được:** suy nghĩ của Claude, chữ Claude viết giữa các lần gọi tool, cửa sổ chưa dùng plugin trong dự án, và việc xảy ra lúc trang không chạy.
- **"Không thấy gì từ …":** phiên đang chạy mà 15 phút không có tin gì. Claude Code không báo khi người dùng bấm Esc, nên trang chỉ nói điều nó biết.
  Phiên đang chờ cấp quyền thì không bị ghi như vậy, dù chờ bao lâu.
- **"Phiên này không gửi hoạt động":** bản plugin cũ, hook bị tổ chức chặn, hoặc phiên dùng thư mục dữ liệu khác với trang.

Hoạt động do hook của Claude Code gửi. Hook chạy nền nên Claude không phải chờ; dự án không mở trang thì hook dừng ngay, không bật Python. Riêng lúc Claude kết
thúc lượt, hook có thể nhắc Claude một câu cố định: còn tin chưa đọc thì chạy lệnh chờ, còn tin đã nhận mà chưa đóng thì trả lời hoặc đóng. Mỗi tin chỉ nhắc một
lần cho mỗi loại.

### 19.4 Trang phải chứng minh mình là trang thật

Trước 0.7, lệnh và hook tìm trang qua một file trong thư mục dự án. Ai ghi được vào thư mục đó có thể chỉ chúng sang chương trình khác, để đọc hoạt động hoặc
bịa câu trả lời. Từ 0.7:

- Địa chỉ trang và một khóa ngẫu nhiên, mới ở mỗi lần bật, nằm trong thư mục người dùng. Trang chứng minh nó giữ khóa trước khi lệnh nói gì, và lại chứng minh ở
  từng câu trả lời. Không chứng minh được thì lệnh dừng và không tin gì.
- Hook ký từng sự kiện bằng khóa đó.
- File trong thư mục dự án chỉ còn nói "có một trang đang hiện dự án này".
- Đánh đổi: hai terminal đặt `ORC_HOME` khác nhau không còn dùng chung một trang. Phiên mở sau nhận lỗi nói rõ dự án đang mở ở trang kia.

### 19.5 Dữ liệu nằm ở đâu, và khi file hỏng

- Câu hỏi, câu trả lời, phiếu báo lỗi: vẫn trong `.git` của dự án.
- Tin của người dùng: trong thư mục người dùng, mỗi dự án một file `messages-<mã dự án>.json`. Tin nằm trong thư mục dự án không bao giờ tới Claude. Trang báo
  "Có tin không do trang này ghi" khi thấy tin như vậy lúc mở dự án; tin chép vào lúc dự án đang mở thì bị bỏ ở lần lưu kế tiếp mà không báo.
- Ảnh và video kèm tin: cũng trong thư mục người dùng, `files-<mã dự án>/`, vì Claude mở file một lúc sau khi nhận tin và không ai ghi được vào dự án mà tráo được
  nó trong lúc đó. Xóa: ngay khi thu hồi tin; 7 ngày sau khi tin xong; 24 giờ nếu thêm mà không gửi; 30 ngày nếu dự án không còn. Tin cũ vẫn ghi tên file.
- Xóa thư mục người dùng, đổi `ORC_HOME`, hoặc dời dự án: tin còn chờ mất, không có báo. Plugin không tự xóa các file tin; file của dự án không còn dùng thì xóa
  tay được khi trang đã tắt.
- **File câu hỏi hỏng** chỉ ảnh hưởng dự án của nó. Lần `inbox start` kế tiếp cất file hỏng cạnh đó với đuôi `.broken-<thời điểm>`, bắt đầu file mới, và Claude
  báo lại. Câu hỏi được đánh số lại từ đầu, nên ô trả lời của một câu mới có thể hiện chữ gõ dở của câu cũ cùng số.
- Lỗi của chính trang ở một dự án không làm các dự án khác ngừng. Trang báo "Trang không hiện được đủ một dự án" và nêu tên.
- **Hạ về 0.6:** bản cũ không thấy các tin; chúng nằm chờ tới khi lên lại 0.7.

### 19.6 Giới hạn

Các chốt ở trên chặn thứ nằm trong thư mục dự án và chặn người ngoài máy. Chúng không chặn được:

- **Chương trình khác chạy bằng chính tài khoản máy của người dùng.** Nó đọc được thư mục người dùng và mọi thứ Claude Code đọc được. Tiện ích của trình duyệt
  cũng vậy.
- **Ai đặt được biến môi trường của phiên bật trang.** Biến `BROWSER` trỏ tới một chương trình thì chương trình đó nhận được địa chỉ mở trang.
- **Tắt trang trước khi cảnh báo hiện.** Cảnh báo "mã bị dùng hai lần" và việc thu hồi tin chỉ có khi trang còn chạy.
- **Bịa dòng hoạt động.** Một dòng ở tab "Hoạt động" không phải bằng chứng rằng Claude đã làm việc đó.
- **Bịa câu hỏi, câu trả lời, phiếu báo lỗi** bằng cách ghi vào file câu hỏi trong `.git` của dự án, như ở 0.6. Chỉ tin nhắn được bảo vệ.
- **Bí mật có dạng lạ.** Che theo mẫu bỏ lọt được, ví dụ mật khẩu có dấu nháy ở giữa, `-DbPassword giá-trị`, lệnh viết thành danh sách `["--password", "…"]`,
  hay biến tên lạ như `SECRET_URL`.

Ngoài ra:

- Trang được bật từ nơi không có trình duyệt (SSH, hoặc `ORC_INBOX_OPEN=0`) thì không bật điều khiển được, cho tới khi trang tắt hẳn rồi được bật lại từ một
  phiên có màn hình.
- `ORC_HOME`, nếu dùng, phải là đường dẫn đầy đủ và giống nhau ở mọi phiên; trên Windows phải có ổ đĩa (`C:\…`), nếu không hook bỏ qua. WSL và container có thư
  mục người dùng riêng.
- Phiên mở từ trước khi cập nhật còn chạy hook và lệnh cũ, với các lỗ hổng của bản cũ, tới khi được mở lại.
- Trang do bản trước 0.4 mở và còn để đó lúc cập nhật thì không tự nối lại: đóng nó, thẻ mới sẽ được mở.

### 19.7 Đã chạy thử đến đâu

Trên Windows, bộ test máy và bộ test trình duyệt (chỉ Chrome) đều đạt, gồm cả việc thay trang của các bản cũ và mở lại file câu hỏi do từng bản cũ ghi ra.

Đã thử đạt trên Windows với phiên Claude Code thật, chạy trong terminal hoặc chạy nền:

- Claude nhận tin, trả lời, và làm theo câu nhắc cuối lượt. Tin kèm ảnh tới 10 MB. Tab "Hoạt động".
- Cho phép và từ chối trên trang: phiên điều phối, subagent, sửa file trong worktree, và một worker của `team start`.
- Yêu cầu được giữ đủ 25 phút, bấm "No" hoặc "Yes" trong Claude Code lúc trang đang giữ, và "Luôn cho phép…" ghi luật vào đúng file.

Chưa thử:

- Plugin trong app Claude trên máy tính (Desktop).
- macOS và Linux: toàn bộ. Firefox và Safari.
- Gửi video trong tin nhắn cho phiên thật.
- Cập nhật một plugin đã cài khi nhiều phiên đang mở.
- Hai worker thật xin quyền cùng lúc.

### 19.8 Duyệt quyền trên trang

Quyết định 30. Điều phối và worker hay dừng lại vì một hộp thoại xin quyền nằm ở cửa sổ khác. Ô "Duyệt quyền trên trang" cho người dùng trả lời ngay ở trang.
**Tắt sẵn**, và chỉ thẻ đã bật điều khiển mới gạt được. Lựa chọn được nhớ cho máy này.

- **Hộp thoại trong Claude Code vẫn hiện song song,** bấm bên nào trước thì tính. Trang tắt, công tắc tắt, không có thẻ nào bật điều khiển, hết hạn, hay bất cứ lỗi gì:
  chỉ còn hộp thoại đó, như khi không có plugin. Riêng yêu cầu của subagent: hộp thoại chỉ hiện khi trang thôi giữ, nên trong lúc giữ chỉ trả lời được ở trang; thẻ nói rõ điều này.
- **Trang không tự cho phép gì, trừ một việc:** Claude dùng `Read` mở đúng file người dùng đã gửi kèm tin, ở đúng phiên đã nhận tin đó. Việc này không cần công tắc bật và
  không hiện thẻ. Tin đã thu hồi hoặc bị nghi thì không còn được. Trang không chạy thì Claude Code hỏi như thường.
- **Thấy gì thì duyệt đúng cái đó.** Thẻ hiện nguyên văn mọi phần của yêu cầu, không che, không cắt. Mô tả do Claude viết đứng riêng, vì nó không phải lệnh. Con trỏ
  đặt ở phần nội dung, nên gõ Enter theo quán tính không duyệt gì.
- **Nút trôi vào dưới con trỏ thì không tính.** Claude trả lời tin, hay thẻ phía trên biến mất, đều đẩy nút đi. Lần bấm chuột chỉ tính khi đúng nút đó đã nằm dưới con trỏ
  suốt 0,4 giây trước lúc bấm; không thì trang nói lần bấm không tính. Lúc nút bị che (ảnh xem lớn, danh sách chọn đang mở) cũng không
  được tính là đã nằm đó, nên bấm đúp để đóng ảnh không duyệt nhầm. Bàn phím không bị chặn như vậy.
- **Chỉ đọc, không có nút:** câu hỏi và kế hoạch của Claude, lệnh theo dõi, yêu cầu dài hơn 32 KiB hoặc có ký tự ẩn, và yêu cầu đụng tới trang, plugin, thư mục người
  dùng của plugin hoặc `.claude`. Loại cuối nhận ra theo chữ, là lưới chứ không phải tường. Sửa file trong worktree do Claude Code tạo (`.claude/worktrees/<tên>/`) thì
  vẫn duyệt được từng lần, trừ khi chính file đó thuộc một thư mục `.claude`; lệnh shell nhắc tới chỗ đó vẫn chỉ đọc.
- **Thẻ chỉ đọc và lời nhắc ở lại tới khi phiên đi tiếp,** không tự mất theo giờ: phiên chạy nền không có cửa sổ, mất thẻ là không ai biết nó đang chờ. Trang hỏi
  Claude Code mỗi phút xem phiên còn chờ không. Lời nhắc của Claude Code tới muộn, ngay sau khi yêu cầu đã được trả lời, thì được hỏi lại trước khi hiện: phiên
  không còn chờ thì bỏ. Với phiên chạy nền, thẻ cho sẵn lệnh `claude attach` để mở ra trả lời.
- **"Luôn cho phép…"** chỉ có khi Claude Code tự gợi ý một luật và luật đó hẹp: một lệnh, nêu ít nhất hai từ, không thuộc loại chạy được mọi thứ (`python`, `bash`,
  `npx`, `docker`…) hay loại nguy hiểm (`rm`, `git push`, `curl`…). Trang cho xem luật, nơi lưu và ai hưởng rồi mới hỏi lại. Trang không tự soạn luật, không ghi file:
  Claude Code ghi vào `.claude/settings.local.json`. Gỡ bằng `/permissions`.
- **Thời hạn:** trang giữ một yêu cầu 25 phút, nhiều nhất 16 yêu cầu. Không còn thẻ nào bật điều khiển quá một phút thì trả về Claude Code; bấm "Tắt điều khiển" hay
  gạt tắt công tắc thì trả về ngay. Một phút đó đủ để tải lại trang rồi bật lại điều khiển.
- **Đã bấm "Yes" trong Claude Code** thì thẻ còn tới khi lệnh xong: Claude Code không báo sớm hơn. Bấm vào thẻ lúc đó không có tác dụng.
- **Từ chối** kèm lý do được: Claude nhận lý do đó là lời của người dùng và không thử đường khác.
- **Mã mở trang bị dùng hai lần:** mọi yêu cầu đang giữ trở về Claude Code, và cảnh báo nêu thẻ đó đã cho phép bao nhiêu lệnh. Quyết định đã gửi thì không rút lại được.
- **Lưu lại gì:** một dòng ở "Đã xong" gồm ai xin, công cụ, đoạn đầu của lệnh (đã che theo mẫu, tối đa 500 ký tự), quyết định, tên luật hoặc lý do
  từ chối. Dòng đó nằm trong thư mục dự án nên sửa được, không phải bằng chứng.

Chưa có: gỡ luật từ trang, trả lời câu hỏi và kế hoạch của Claude trên trang.
