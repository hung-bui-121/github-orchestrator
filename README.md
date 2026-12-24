# github-orchestrator

Plugin Claude Code giúp team nhỏ quản lý issue và source code trên GitHub, kể cả khi bạn không rành git.

- **Issue:** tạo (có tìm trùng), phân loại, chia nhỏ, xem việc cần làm.
- **Báo lỗi cho QC:** mỗi dự án có sẵn phiếu "Báo lỗi" trên trang, QC tự gửi lúc nào cũng được, kéo thả hoặc dán ảnh, video; chọn mức độ và giao cho
  một người. Sửa xong thì QC kiểm tra lại.
- **Nhánh:** tạo từ issue, luôn dựa trên source mới nhất, mang theo thay đổi đang có.
- **Review trước khi commit:** một lượt xét đúng phạm vi issue, một lượt xét theo quy tắc code. Chỉ commit file đã duyệt.
- **Đưa code lên:** mở pull request, hoặc đưa thẳng vào nhánh chính thành một commit cho mỗi issue.
- **Giao việc cho worker:** Claude điều phối, các worker viết code song song, mỗi issue một thư mục riêng. Worker thiếu thông tin thì hỏi bạn; code
  qua review và test mới được đưa lên.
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

Cần Git 2.38, Python 3.8 và GitHub CLI 2.99 trở lên. Python thiếu hoặc bản quá cũ thì plugin tự cài hoặc hướng dẫn. Trên Windows cần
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
| "bắt đầu làm issue 12" | Tạo nhánh, nhận issue |
| "giao worker làm issue 12 và 15" | Hỏi bạn duyệt danh sách, cho worker làm song song, review rồi đưa lên từng issue |
| "làm tiếp việc đang dở" | Tiếp tục các issue bị ngắt giữa chừng |
| "xong rồi, đẩy code lên" | Review, hỏi bạn xác nhận, commit, test, rồi mở PR hoặc đưa vào nhánh chính |

## Cấu hình

`.github/orchestrator.json` trong project. Chỉ bản trên nhánh chính có hiệu lực.

```json
{
  "version": 1,
  "base_branch": "main",
  "delivery": { "mode": "direct" },
  "issue": { "optional_for": ["chore", "docs"] },
  "checks": ["npm test"],
  "workers": { "max_parallel": 2, "setup": ["npm ci"] }
}
```

- `delivery.mode`: `pr` (mặc định) hoặc `direct`. Với `direct`, không có người thứ hai xem code và GitHub Actions chỉ chạy sau khi
  code đã vào nhánh chính, nên hãy khai báo `checks`.
- `checks`: lệnh phải chạy thành công trước khi đưa code lên.
- `workers`: số worker chạy cùng lúc (1 đến 5), lệnh chuẩn bị cho mỗi thư mục mới, `by_label` để chọn agent theo label.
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
