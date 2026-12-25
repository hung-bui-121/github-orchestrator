# github-orchestrator

Plugin Claude Code giúp team nhỏ quản lý issue và source code trên GitHub, kể cả khi bạn không rành git.

- **Issue:** tạo (có tìm trùng), phân loại, chia nhỏ, xem việc cần làm.
- **Báo lỗi cho QC:** mỗi dự án có sẵn phiếu "Báo lỗi" trên trang, QC tự gửi lúc nào cũng được, kéo thả hoặc dán ảnh, video; chọn mức độ và giao cho
  một người. Sửa xong thì QC kiểm tra lại.
- **Nhánh:** tạo từ issue, luôn dựa trên source mới nhất, mang theo thay đổi đang có.
- **Review trước khi commit:** một lượt xét đúng phạm vi issue, một lượt xét theo quy tắc code. Chỉ commit file đã duyệt.
- **Đưa code lên:** mở pull request, hoặc đưa thẳng vào nhánh chính thành một commit cho mỗi issue.
- **Đội worker:** một cửa sổ Claude điều phối, một hay vài worker viết code. Worker là phiên Claude riêng, có thư mục riêng, làm hết issue này đến
  issue khác. Issue nào sẵn sàng thì được giao ngay. Worker thiếu thông tin thì hỏi bạn; code qua review và test mới được đưa lên.
- **Trang câu hỏi:** Claude hỏi trên một trang web trên máy bạn, có số báo câu chưa trả lời. Mỗi dự án có một mục "Điều phối" liệt kê câu cần trả lời; bạn trả
  lời ở đó, Claude tự làm tiếp. Nhiều dự án chạy
  cùng lúc vẫn dùng chung một trang; có theme sáng, tối.

Xem [thiết kế](docs/design.md).

## Cài đặt

Repo này là private, nên trước hết máy cần có Git và đăng nhập GitHub bằng account có quyền đọc repo:

```
winget install --id GitHub.cli          # Windows; macOS: brew install gh
gh auth login --hostname github.com --git-protocol https --web
gh auth setup-git
```

Máy có nhiều account thì đăng nhập từng account một lần. Sau đó, trong Claude Code, gõ:

```
/plugin marketplace add hung-bui-121/github-orchestrator
/plugin install github-orchestrator@github-orchestrator
```

Cần Git 2.38, Python 3.8 và GitHub CLI 2.99 trở lên; đội worker cần thêm Claude Code 2.1.234 trở lên. Python thiếu hoặc bản quá cũ thì plugin tự cài hoặc hướng dẫn. Trên Windows cần
Git for Windows.

## Cách dùng

Mở project trong Claude Code rồi nói bình thường:

| Bạn nói | Plugin làm |
|---|---|
| "cài đặt plugin cho dự án" | Chọn account, cách đưa code lên, lệnh test, label (làm một lần cho mỗi repo) |
| "tạo issue: nút đăng nhập không bấm được" | Tìm trùng, soạn issue, hỏi lại rồi tạo |
| "báo bug", hoặc gửi phiếu "Báo lỗi" trên trang | Soạn issue kèm ảnh, video, hỏi lại rồi tạo và giao người |
| "có bug nào cần kiểm tra lại?" | Liệt kê bug đã sửa; chưa đạt thì mở lại kèm bằng chứng mới |
| "còn việc gì làm được?" | Liệt kê issue sẵn sàng |
| "khởi động orchestrator" | Mở trang câu hỏi, bật đội worker, làm tiếp việc dở, giao các issue sẵn sàng |
| "giao worker làm issue 12 và 15" | Chọn worker cho từng issue, review rồi đưa lên lần lượt |
| "đăng ký làm worker" | Cửa sổ Claude này vào đội và nhận issue |
| "dừng worker" | Worker rảnh dừng ngay, worker đang bận dừng sau khi xong issue |
| "bắt đầu làm issue 12, làm cùng tôi ở đây" | Tạo nhánh, nhận issue để làm ngay trong thư mục này |
| "làm tiếp việc đang dở" | Tiếp tục các issue bị ngắt giữa chừng |
| "xong rồi, đẩy code lên" | Review, hỏi bạn xác nhận, commit, test, rồi mở PR hoặc đưa vào nhánh chính |

## Đội worker

Trong một dự án đã cài đặt, nói "khởi động orchestrator". Cửa sổ Claude đó thành điều phối viên: nó giao việc, review, đưa code lên và là nơi duy nhất nói
chuyện với bạn. Mỗi máy chỉ một cửa sổ điều phối một dự án.

- **Thư mục:** mỗi worker có một bản đầy đủ của dự án, mặc định nằm cạnh dự án trong `<tên dự án>-workers`. Muốn đặt ở ổ khác thì nói với Claude. Trước khi tạo,
  plugin kiểm tra dung lượng trống.
- **Lần đầu:** dự án phải được mở bằng Claude Code và chọn tin cậy một lần; các thư mục worker dùng chung sự tin cậy đó. Nếu plugin vẫn báo một thư mục chưa được
  tin cậy thì mở terminal ở đó, chạy `claude`, đồng ý câu hỏi rồi đóng lại, sau đó nói "bật worker".
- **Tự giao việc:** mọi issue có label `status:ready` được giao mà không hỏi lại. Việc liên quan tới nhau vào cùng một worker, việc khẩn được làm trước.
  Với `direct` và `auto_merge`, code của worker vào nhánh chính mà không có người xem trước. Muốn xem trước thì tắt `auto_merge` hoặc dùng `pr`.
- **Quyền:** worker tự sửa file trong thư mục của nó, chạy các lệnh trong `checks` và `workers.allow`. Lệnh khác thì nó dừng lại hỏi; trang câu hỏi báo worker nào đang chờ,
  bạn trả lời bằng `claude attach <mã phiên>` trong terminal. Lệnh hay dùng thì thêm vào `workers.allow`.
- **Chỉ dùng với repo mà bạn tin người viết issue.** Worker chạy test của dự án và cũng sửa được test, tức là nó chạy được code tùy ý trên máy bạn bằng
  quyền của bạn. Nội dung issue được đánh dấu là dữ liệu chứ không phải mệnh lệnh, nhưng đó không phải hàng rào tuyệt đối.
- **Khi đóng máy hoặc đóng cửa sổ:** không mất việc. Worker làm nốt issue rồi dừng; lần sau nói "khởi động orchestrator" là tiếp tục.
- **Cửa sổ của bạn cũng có thể làm worker:** tạo một thư mục bằng `git worktree add --detach <thư mục>`, mở Claude Code ở đó, nói "đăng ký làm worker". Nói "rời đội" để thôi. Plugin không bao giờ xóa thư mục này.

Đã chạy thử trên Windows. **macOS: chưa được chạy thử trên máy Mac thật.** Trên Mac và Linux, hãy nói "kiểm tra worker trên máy này" trước khi dùng: trong tối đa
3 phút, plugin mở một worker tạm, giao một việc nhỏ, dọn sạch rồi báo từng bước đạt hay lỗi gì. Kết quả không chứa dữ liệu riêng, có thể gửi cho người làm plugin.

## Cấu hình

`.github/orchestrator.json` trong project. Chỉ bản trên nhánh chính có hiệu lực.

```json
{
  "version": 1,
  "base_branch": "main",
  "delivery": { "mode": "direct" },
  "issue": { "optional_for": ["chore", "docs"] },
  "checks": ["npm test"],
  "workers": { "count": 2, "setup": ["npm ci"], "allow": ["Bash(npm *)"] }
}
```

- `delivery.mode`: `pr` (mặc định) hoặc `direct`. Với `direct`, không có người thứ hai xem code và GitHub Actions chỉ chạy sau khi
  code đã vào nhánh chính, nên hãy khai báo `checks`.
- `checks`: lệnh phải chạy thành công trước khi đưa code lên.
- `workers`: `count` là số worker (1 đến 5, mặc định 1), `setup` là lệnh chuẩn bị cho thư mục mới, `allow` là các quyền worker có sẵn, không cần hỏi:
  `Bash(<chương trình> ...)`, `PowerShell(<chương trình> ...)`, `WebSearch`, `WebFetch(domain:...)` hoặc `mcp__<server>`. Dạng rộng hơn như `Bash` hay `Bash(*)` bị từ chối.
  `by_label` để chọn agent theo label. Bản cũ ghi `max_parallel` vẫn dùng được. Thư mục, số worker và cách xin quyền của riêng một máy được lưu trên máy đó,
  không nằm trong file này.
- `delivery.auto_merge`: mặc định tắt. Bật cùng `direct` thì code của worker tự vào nhánh chính khi review và `checks` đều đạt, không có người xem
  trước. Chỉ nên bật khi `checks` bao được những phần quan trọng.
- Quy tắc review riêng của dự án: `.github/review-rules.md`. Chỉ quy tắc mức `blocker` mới chặn commit.

**Nhiều account GitHub:** mỗi repo ghi nhớ một account, plugin tự dùng đúng account đó và không tự đổi account đang chọn của máy.
Muốn dùng PAT thì đặt biến môi trường `GH_TOKEN`; nếu token này thuộc account khác với account đã chọn, plugin dừng và báo.

## Quy ước

Nhánh `feature/12-dang-nhap-google`, commit `feat: #12 Đăng nhập Google`. Nhánh chính không bao giờ bị force push.

## Phát triển

```
python tests/run.py                # toàn bộ test, chạy song song
python tests/run.py test_account   # một module
python tests/browser/run.py        # trang câu hỏi trên Chrome hoặc Edge
claude --plugin-dir plugins/github-orchestrator
python tests/sandbox/run.py OWNER/REPO   # thử trên GitHub thật, chỉ dùng repo nháp
```

Hợp đồng kỹ thuật: [docs/architecture.md](docs/architecture.md).
