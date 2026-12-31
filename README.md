# github-orchestrator

Plugin Claude Code giúp team nhỏ quản lý issue và source code trên GitHub, kể cả khi bạn không rành git.

- **Issue:** tạo (có tìm trùng), phân loại, chia nhỏ, xem việc cần làm.
- **Báo lỗi cho QC:** mỗi dự án có sẵn phiếu "Báo lỗi" trên trang, QC tự gửi lúc nào cũng được, kéo thả hoặc dán ảnh, video; chọn mức độ và giao cho
  một người.
- **Kiểm tra lại bug đã sửa:** dự án bật tính năng này thì bug do ai báo, sửa xong sẽ chờ chính người đó kiểm tra. Trang câu hỏi có mục "Chờ bạn kiểm tra",
  mỗi bug một nút để xác nhận và đóng. Bug Claude tự thấy trong lúc làm việc thì sửa xong là đóng luôn.
- **Bắt đầu từ thư mục trống:** mở Claude Code ở một thư mục trống, nêu repo, chọn tải bản đầy đủ hay bản lite. Plugin tải dự án về chính thư mục đó.
- **Bản lite cho người báo lỗi:** không tải source về máy nên repo lớn hay nhỏ đều như nhau. Báo lỗi và quản lý issue như thường; khi cần làm code thì chuyển
  thành bản đầy đủ ngay tại chỗ.
- **Nhánh:** tạo từ issue, luôn dựa trên source mới nhất, mang theo thay đổi đang có.
- **Review trước khi commit:** một lượt xét đúng phạm vi issue, một lượt xét theo quy tắc code. Chỉ commit file đã duyệt.
- **Đưa code lên:** mở pull request, hoặc đưa thẳng vào nhánh chính thành một commit cho mỗi issue.
- **Đội worker:** một cửa sổ Claude điều phối, một hay vài worker viết code. Worker là phiên Claude riêng, có thư mục riêng, làm hết issue này đến
  issue khác. Issue nào sẵn sàng thì được giao ngay. Worker thiếu thông tin thì hỏi bạn; code qua review và test mới được đưa lên.
- **Trang câu hỏi:** Claude hỏi trên một trang web trên máy bạn, có số báo câu chưa trả lời. Mỗi dự án có một mục "Điều phối" liệt kê câu cần trả lời; bạn trả
  lời ở đó, Claude tự làm tiếp. Nhiều dự án chạy
  cùng lúc vẫn dùng chung một trang; có theme sáng, tối.
- **Nhắn điều phối và xem hoạt động (bản 0.7):** giao việc cho Claude ngay trên trang, không phải sang terminal. Tab "Hoạt động" cho xem điều phối và các
  worker đang làm gì. Muốn thì bật thêm việc duyệt quyền ngay trên trang.

Xem [thiết kế](docs/design.md).

## Cài đặt

Trong Claude Code, gõ:

```
/plugin marketplace add hung-bui-121/github-orchestrator
/plugin install github-orchestrator@github-orchestrator
```

Để làm việc với repo **của dự án bạn**, máy cần có Git, GitHub CLI và đã đăng nhập GitHub:

```
winget install --id GitHub.cli          # Windows; macOS: brew install gh
gh auth login --hostname github.com --git-protocol https --web
```

Máy có nhiều account thì đăng nhập từng account một lần.

Khi plugin tải hoặc đẩy source qua địa chỉ HTTPS, nó tự lấy đăng nhập từ `gh`, nên không cần chạy `gh auth setup-git`. Chỉ khi bạn tự gõ lệnh git
(`git clone`, `git push`) với một repo private thì git của bạn mới cần đăng nhập riêng, ví dụ bằng `gh auth setup-git`.

Cần Git 2.38, Python 3.8 và GitHub CLI 2.99 trở lên; đội worker cần thêm Claude Code 2.1.234 trở lên. Git, Python hoặc GitHub CLI thiếu hoặc bản quá cũ thì plugin
tự cài hoặc hướng dẫn; việc đăng nhập thì bạn tự làm. Trên Windows cần Git for Windows.

## Cách dùng

Mở project trong Claude Code, hoặc mở một thư mục trống, rồi nói bình thường:

| Bạn nói | Plugin làm |
|---|---|
| Ở một thư mục trống: "báo bug cho repo `owner/repo`", hoặc "khởi động orchestrator" | Hỏi repo nào, hỏi tải bản lite hay bản đầy đủ, rồi tải về chính thư mục đó |
| "chuyển sang bản đầy đủ" | Tải source vào chính thư mục bản lite; câu hỏi và phiếu báo lỗi còn nguyên |
| "cài đặt plugin cho dự án" | Chọn account, cách đưa code lên, lệnh test, label (làm một lần cho mỗi repo) |
| "tạo issue: nút đăng nhập không bấm được" | Tìm trùng, soạn issue, hỏi lại rồi tạo |
| "báo bug", hoặc gửi phiếu "Báo lỗi" trên trang | Soạn issue kèm ảnh, video, hỏi lại rồi tạo và giao người |
| "có bug nào cần kiểm tra lại?" | Liệt kê bug đã sửa đang chờ bạn kiểm tra |
| "bug 20 đạt rồi", hoặc nút "Đã kiểm tra, đóng bug" trên trang | Đóng bug |
| "bug 20 chưa hết", kèm ảnh hoặc video | Ghi bằng chứng mới vào issue và đưa bug về hàng chờ sửa |
| "còn việc gì làm được?" | Liệt kê issue sẵn sàng |
| "khởi động orchestrator" | Mở trang câu hỏi, bật đội worker, làm tiếp việc dở, giao các issue sẵn sàng. Ở bản lite: chỉ mở trang và chờ phiếu báo lỗi, không bật worker |
| "giao worker làm issue 12 và 15" | Chọn worker cho từng issue, review rồi đưa lên lần lượt |
| "đăng ký làm worker" | Cửa sổ Claude này vào đội và nhận issue |
| "dừng worker" | Worker rảnh dừng ngay, worker đang bận dừng sau khi xong issue |
| "bắt đầu làm issue 12, làm cùng tôi ở đây" | Tạo nhánh, nhận issue để làm ngay trong thư mục này |
| "làm tiếp việc đang dở" | Tiếp tục các issue bị ngắt giữa chừng |
| "xong rồi, đẩy code lên" | Review, hỏi bạn xác nhận, commit, test, rồi mở PR hoặc đưa vào nhánh chính |

Khi trang câu hỏi đang mở, bạn cũng gõ được những câu trên vào ô "Nhắn điều phối" của trang.

## Bản lite và bản đầy đủ

Dành cho người chỉ báo lỗi và theo dõi issue, không cần source trên máy. Mở Claude Code ở một **thư mục trống** rồi nói việc bạn cần, ví dụ "báo bug".
Plugin hỏi ngay trong chat, nhiều nhất hai lượt:

1. **Repo nào.** Dán `owner/repo`, hoặc bất kỳ địa chỉ github.com nào của repo: trang repo, trang một issue, địa chỉ dùng để clone. Không có danh sách để
   chọn. Địa chỉ có kèm mật khẩu hoặc token thì plugin bỏ phần đó, không lưu, và báo cho bạn.
2. **Tải bản nào.** Trước khi bạn chọn, plugin cho biết repo là private hay public, đang dùng account nào, account đó có quyền gì, và repo nặng khoảng bao nhiêu
   trên GitHub.

Bạn nói rõ cả repo lẫn bản muốn tải ngay từ đầu ("báo bug cho repo `owner/repo`, bản lite") thì plugin không hỏi lại, chỉ nhắc một dòng về repo và account
đang dùng rồi làm. Trước khi bạn đồng ý, plugin không tạo gì trong thư mục.

| | Bản lite | Bản đầy đủ |
|---|---|---|
| Trong thư mục có gì | Chỉ `.git` và `.claude`. Không có source, không có lịch sử | Toàn bộ source và lịch sử, như một lần `git clone` |
| Dung lượng | Vài chục KB lúc mới tạo, repo lớn hay nhỏ đều vậy | Bằng cả repo. Plugin kiểm tra chỗ trống trước khi tải |
| Dùng cho | Báo lỗi và quản lý issue | Mọi việc |

**Bản lite là gì.** Một thư mục git rỗng, chỉ ghi nhớ địa chỉ repo và account dùng cho repo đó. Git không tải gì về. Cấu hình của dự án và mẫu issue được đọc
thẳng từ GitHub mỗi lần cần, nên luôn là bản mới nhất.

**Bản lite làm được** mọi việc về issue và trang câu hỏi:

- Phiếu "Báo lỗi" có sẵn trên trang, kèm ảnh, video và mức độ.
- Danh sách người để giao bug.
- Tìm bug trùng trước khi tạo.
- Kiểm tra lại bug đã sửa, kể cả mục "Chờ bạn kiểm tra" trên trang và nút của nó.
- Tạo, xem, bình luận, phân loại, đóng issue.

**Bản lite không làm việc về code.** Tạo nhánh, review, đưa code lên, giao việc cho worker, bật đội worker, đăng ký làm worker và cài đặt dự án đều bị từ chối
bằng cùng một câu: đây là bản lite, trên máy không có source. Có hai lối ra: nói "chuyển sang bản đầy đủ", hoặc mở Claude Code ở một bản đầy đủ của dự án. Dự
án chưa được cài đặt cho plugin thì nhờ lead chạy cài đặt từ một bản đầy đủ.

**Chuyển sang bản đầy đủ.** Nói "chuyển sang bản đầy đủ". Plugin tải source vào chính thư mục đó; với repo lớn có thể mất nhiều phút. Câu hỏi, phiếu báo lỗi,
file đã tải lên trang và account đã chọn còn nguyên. Plugin không ghi đè và không xóa file nào: trong thư mục có file trùng tên với file của dự án thì nó dừng
và nêu tên, bạn đổi tên hoặc chuyển file đi rồi nói lại. Bị ngắt giữa chừng thì thư mục vẫn là một bản lite dùng được; nói lại câu đó để tải tiếp. Dự án có
file mà máy không chứa được (đường dẫn quá dài, hoặc tên file máy không cho đặt) thì plugin dừng, nêu tên các file đó và nói cách xử lý; bản lite vẫn dùng
được. Không có chiều ngược lại: bản đầy đủ không trở lại thành bản lite.

Hai điều cần biết khi chuyển:

- Thứ bạn đã `git add` mà chưa commit trong thư mục bản lite thì sau khi chuyển không còn ở trạng thái đã add. File trên đĩa không bị đụng tới; `git add`
  lại là được.
- Thư mục bản lite đã có commit của riêng bạn, không nối với source của dự án: plugin dừng, không đổi gì, và nhờ bạn lấy bản đầy đủ ở một thư mục trống. Bản
  lite và file của bạn còn nguyên.

**Thư mục đã có file mà chưa có git:** plugin không tải dự án vào đó. Hãy tạo một thư mục trống rồi mở Claude Code ở đó. Thư mục chỉ có `.claude` vẫn tính là
trống.

**Đừng xóa thư mục bản lite khi còn việc dở.** Câu hỏi, phiếu đã gửi mà chưa thành issue, và ảnh, video đã tải lên trang đều nằm trong `.git` của thư mục này.

Repo đã clone đầy đủ từ trước thì dùng y như cũ.

**Đã chạy thử đến đâu.** Trên Windows, bộ test máy và bộ test trình duyệt đều đạt. Trên một repo sandbox private của GitHub thật, với một account GitHub có
quyền admin, hai kịch bản đã chạy đạt, kể cả sau các lượt sửa lỗi của bản lite: bản lite từ thư mục trống (báo một bug kèm ảnh và người nhận, việc về code bị
từ chối, cấu hình mới được đọc từ GitHub, chuyển sang bản đầy đủ tại chỗ, rồi làm việc với issue trong chính thư mục đó), và bản đầy đủ từ thư mục trống (rồi
đưa code thẳng vào nhánh chính trong thư mục đó). Chưa được chạy thử: macOS, repo rất lớn, máy chủ Git LFS thật, account thứ hai, máy có nhiều account trên
GitHub thật, và một phiên Claude Code thật đi qua hai lượt hỏi trong chat.

## Kiểm tra lại bug đã sửa

Chỉ có khi dự án bật `issue.verify` trong cấu hình, ví dụ `"issue": { "verify": ["bug"] }`; lúc cài đặt plugin cho dự án, Claude có hỏi. **Dự án không bật
thì không có gì thay đổi:** bug sửa xong là đóng, commit vẫn viết `fix: #20 …`, trang không có mục mới.

Khi đã bật, ai thấy lỗi thì người đó xác nhận lỗi đã hết:

- **Bug Claude tự thấy** trong lúc làm việc (Claude hỏi, bạn đồng ý cho tạo) mang label `origin:agent`. Sửa xong là đóng luôn, không ai phải kiểm tra.
- **Bug do người báo** sửa xong vẫn **mở** và chờ chính người báo, tức người đã tạo issue. Đó là mọi bug còn lại: phiếu "Báo lỗi", lỗi bạn kể trong chat,
  issue tạo trên github.com, bug có từ trước bản 0.7.
- **Ngoại lệ:** bug do một ứng dụng hay tích hợp tạo ra (ví dụ GitHub Actions), và bug mà người báo không còn tài khoản GitHub, thì không ai kiểm tra được,
  nên cũng đóng luôn khi bản sửa vào. Bug như vậy đã đang chờ từ trước thì ai có quyền ghi lên repo nhắn Claude "bug 20 đạt rồi" để xác nhận thay.

**Mục "Chờ bạn kiểm tra" trên trang câu hỏi.** Mỗi dự án có thêm mục này. Nó liệt kê bug do chính bạn báo đã sửa xong, bug chờ lâu nhất đứng đầu. Mục có số
riêng; số trên thẻ trình duyệt vẫn chỉ đếm câu Claude đang hỏi bạn.

- Mỗi bug có một nút **"Đã kiểm tra, đóng bug"**. Bấm là bug được đóng trên GitHub, và tab "Đã xong" có thêm một dòng.
- Nút cần một phiên Claude Code của dự án đang mở và đang chờ bạn trên trang, ví dụ sau "khởi động orchestrator": chính phiên đó thay bạn đóng bug trên
  GitHub.
- Khi chưa làm được, trang nói rõ vì sao và bug vẫn ở trong danh sách để bấm lại. Ví dụ: "Chưa đóng được #20: Claude của dự án đang bận hoặc đã tắt. Bấm
  lại, hoặc nhắn Claude: bug #20 đạt rồi." Mất mạng hoặc GitHub lỗi cũng được báo như vậy. Một lần bấm không có phiên nào nhận trong 60 giây thì bị bỏ,
  không bao giờ được làm muộn mà bạn không biết.
- Account chưa có quyền ghi lên repo thì trang nói "Tài khoản này cần quyền Write trên repo để đóng bug." và các nút của dự án tắt.
- Không còn phiên Claude Code nào của dự án: danh sách giữ nguyên, nút tắt, kèm câu "Mở Claude Code ở dự án này để dùng nút."
- **"Xem lại":** danh sách được đọc lại từ GitHub 5 phút một lần, và trang ghi "Cập nhật lúc …". Bấm "Xem lại" để đọc ngay.
- **Chưa hết lỗi** thì không có nút. Nhắn Claude, ví dụ "bug 20 chưa hết", kèm ảnh hoặc video. Claude ghi bằng chứng vào issue và đưa bug về hàng chờ sửa.
- Bạn cũng có thể xác nhận trong chat: "bug 20 đạt rồi".

**Commit và pull request.** Ở dự án bật kiểm tra lại, tiêu đề commit và pull request của bug là `fix: issue #20 Sửa nút Lưu`, thay cho `fix: #20 Sửa nút Lưu`.
Lý do: GitHub tự đóng issue khi thấy `fix: #20` trên nhánh chính, mà bug do người báo phải ở lại mở cho tới khi người đó kiểm tra. Dự án không bật vẫn viết
`fix: #20 …`.

**Khi dùng pull request.** Bug vào danh sách chờ lúc pull request của nó được merge. Nếu sau đó có thêm một pull request nữa đang mở cho cùng bug, bug tạm rời
danh sách cho tới khi pull request đó được merge hoặc đóng.

**Bug bị mở lại.** Bug đã xác nhận xong mà lỗi quay lại thì mở lại issue trên GitHub. Bug đó coi như bị trả về: nó không nằm trong danh sách chờ trong lúc
được sửa lại, và vào lại danh sách khi bản sửa mới vào nhánh chính. Một bug đang chờ sau khi pull request được merge mà bị đóng nhầm rồi mở lại cũng rời danh sách; nhắn Claude "đưa bug 20 về chờ
kiểm tra" (label `status:needs-verify`) để nó hiện lại.

**Bug cũ.** Bug mà bản 0.6 đã đóng kèm nhãn chờ kiểm tra vẫn hiện trong danh sách. Nút khi đó ghi "Đã kiểm tra" và chỉ còn việc gỡ nhãn.

**Bản lite** làm được tất cả những việc trên, trừ một việc: không tạo được bug mang dấu "Claude tự thấy". Ở bản lite, mọi bug đều là bug do người báo. Ở
phiên đầu tiên của một thư mục bản lite, mục "Chờ bạn kiểm tra" hiện sau khoảng một phút.

**Lần đầu sau khi lên 0.7,** ở mỗi bản clone của dự án đang bật kiểm tra lại, plugin nhắc một lần về các thay đổi này.

**Đã chạy thử đến đâu.** Trên Windows, bộ test máy và bộ test trình duyệt đều đạt. Trên một repo sandbox private của GitHub thật, các kịch bản sau đã chạy
đạt: đưa code thẳng vào nhánh chính, mở pull request (kể cả làm lại issue trước khi pull request được merge, và chuỗi đạt, mở lại, làm lại, không còn trong
danh sách), bug do Claude tạo, và bản lite kể cả một lần bấm nút. Chưa được chạy thử: account GitHub thứ hai (thành
viên chỉ thấy bug do mình báo, và việc xác nhận thay người khác), máy có nhiều account trên GitHub thật, macOS, repo lớn, trường hợp một bug có pull request
thứ hai trên GitHub thật, việc mở lại issue bằng nút "Reopen" trên github.com (mới thử bằng lệnh `gh`), và bug của ứng dụng hoặc của người báo không còn tài khoản
trên GitHub thật.

## Nhắn điều phối và xem hoạt động

**Nhắn điều phối.** Trên trang câu hỏi, mục "Điều phối" của mỗi dự án có ô "Nhắn điều phối". Gõ rồi nhấn Enter, hoặc bấm "Gửi cho Claude"; muốn xuống dòng
thì nhấn Ctrl+Enter (trên Mac là ⌘Enter) hoặc Shift+Enter. Claude coi đó là lời của bạn, như gõ trong terminal, và câu trả lời hiện ngay dưới tin.

- Trang ghi rõ tin đang ở đâu: chưa nhận, đã nhận, đã trả lời. Claude chưa nhận thì bạn còn "Thu hồi" được.
- Cần một phiên Claude Code của dự án đang mở và đang chờ trên trang, ví dụ sau "khởi động orchestrator". Trang báo "phiên chưa chạy lệnh chờ" thì gõ một
  câu bất kỳ trong Claude Code. Claude đang bận thì đọc tin ở bước kế tiếp; trang không ngắt được việc đang chạy.
- Đính kèm được ảnh và video: dán bằng Ctrl+V, kéo thả, hoặc bấm "Thêm ảnh, video"; phải viết kèm một câu. File nằm trong thư mục người dùng trên máy bạn, xóa
  7 ngày sau khi tin xong. Chưa đính kèm được loại file khác, chưa chạy được lệnh bắt đầu bằng `/`. Tin nhắn không thay được việc duyệt quyền.

**Bật điều khiển.** Chỉ thẻ trình duyệt đã bật điều khiển mới nhắn được. Thẻ do plugin tự mở thì có sẵn. Tải lại trang là mất: bấm "Bật điều khiển" để có
lại, một thẻ phụ hiện lên rồi tự đóng. Thẻ mở bằng địa chỉ Claude đưa trong chat chỉ trả lời câu hỏi và báo lỗi được; bấm "Mở thẻ điều khiển" để có một thẻ
nhắn được.

**Tab "Hoạt động".** Hiện trực tiếp từng phiên và worker của dự án: câu bạn gõ, lệnh Claude chạy kèm kết quả rút gọn, subagent, lúc xong lượt, lúc chờ cấp
quyền. Chỉ để xem. Dữ liệu nằm trong bộ nhớ của trang, tắt trang là hết. Không thấy được suy nghĩ của Claude và những gì xảy ra lúc trang không chạy.

**Duyệt quyền trên trang.** Tắt sẵn. Bật bằng ô "Duyệt quyền trên trang" ở đầu trang, trên thẻ đã bật điều khiển. Khi đó, lúc điều phối hoặc worker xin
quyền, trang hiện nguyên văn yêu cầu với các nút "Cho phép lần này", "Luôn cho phép…", "Từ chối" (kèm lý do nếu muốn) và "Để tôi bấm trong Claude Code".

- Hộp thoại trong Claude Code vẫn hiện, bấm ở đâu trước thì tính. Đã bấm cho phép ở đó thì thẻ trên trang còn tới khi lệnh chạy xong, bấm thêm không có tác dụng.
  Riêng yêu cầu của subagent chỉ trả lời được ở trang: hộp thoại chỉ hiện khi bạn bấm "Để tôi bấm trong Claude Code" hoặc khi trang thôi giữ.
- Trang giữ một yêu cầu tối đa 25 phút, và tối đa 16 yêu cầu cùng lúc. Hết hạn thì bấm trong Claude Code. Tải lại trang (F5) thì phải bật lại điều khiển trong
  một phút, quá đó yêu cầu cũng trở về Claude Code.
- **Không duyệt được trên trang**, chỉ đọc: câu hỏi và kế hoạch của Claude, lệnh theo dõi (`Monitor`), yêu cầu quá dài hoặc có ký tự ẩn, và thứ đụng tới trang này,
  plugin hoặc thư mục `.claude` (trừ sửa file trong worktree Claude Code tạo ở `.claude/worktrees/`). Việc nhận ra loại cuối chỉ dựa vào chữ trong lệnh nên bỏ lọt được: lớp bảo vệ thật là bạn đọc lệnh trước khi bấm.
- **"Luôn cho phép…"** cho xem đúng luật sẽ lưu rồi mới hỏi lại. Nút không có với lệnh nguy hiểm, lệnh ghép, lệnh chạy được mọi thứ (`python`, `bash`, `npx`…) và luật
  quá rộng. Claude Code ghi luật vào `.claude/settings.local.json`: trên Windows ở thư mục của phiên xin quyền, nên luật của một worker chỉ worker đó hưởng; trên
  macOS và Linux, theo tài liệu Claude Code, ở thư mục gốc của dự án nên mọi phiên cùng hưởng. Gỡ luật: gõ `/permissions` trong Claude Code.
- **Ngoại lệ duy nhất, kể cả khi công tắc tắt:** Claude mở đúng ảnh, video bạn vừa gửi kèm tin, ở đúng phiên nhận tin, thì trang tự cho phép. Mọi thứ khác vẫn hỏi.
- Dòng trong "Đã xong" ghi bạn đã bấm gì, để nhớ lại. Nó không phải bằng chứng: chương trình ghi được vào thư mục dự án thì sửa được dòng đó.

**Những điều trang không chặn được.** Trang chỉ nghe trên máy bạn. Tin của bạn và ảnh, video kèm theo chỉ lưu trong thư mục người dùng, nên file trong dự án
không giả làm tin của bạn được. Nhưng:

- **Chương trình khác chạy bằng tài khoản máy của bạn** đọc được những gì bạn đọc được, kể cả khóa của trang. Biến môi trường `BROWSER` trỏ tới một chương
  trình thì chương trình đó nhận được địa chỉ mở trang. Trang có cảnh báo khi mã mở trang bị dùng hai lần, nhưng chương trình đó có thể tắt trang trước khi
  cảnh báo hiện.
- **Nội dung bịa:** dòng ở tab "Hoạt động", và câu hỏi, câu trả lời, phiếu báo lỗi ghi thẳng vào file trong `.git` của dự án. Đừng coi một dòng hoạt động
  là bằng chứng.
- **Mật khẩu, token có dạng lạ:** tab "Hoạt động" che theo mẫu, nên vẫn có thể bỏ sót.

**Khi file câu hỏi của một dự án bị hỏng,** các dự án khác vẫn chạy. Lần bật trang sau, file hỏng được cất riêng và dự án đó bắt đầu lại; số thứ tự câu hỏi
cũng tính lại từ đầu, nên ô trả lời của câu mới có thể hiện chữ bạn gõ dở cho câu cũ. File tin nhắn bị hỏng (do đĩa hoặc chương trình khác) cũng được cất riêng, và
tin đang chờ trong đó phải gửi lại.

**Lên 0.7 từ bản cũ.** Sau khi cập nhật, hãy đóng và mở lại các cửa sổ Claude Code đang chạy: cửa sổ chưa mở lại vẫn chạy như bản cũ, kể cả các lỗ hổng của
nó, không nhận tin và không gửi hoạt động. Thẻ trang câu hỏi tự nối lại, rồi bấm "Bật điều khiển". Riêng thẻ của bản trước 0.4 thì đóng đi, thẻ mới sẽ được
mở.

**Đã chạy thử đến đâu.** Trên Windows, bộ test máy và bộ test trình duyệt đều đạt. Với phiên Claude Code thật, chạy trong terminal hoặc
chạy nền, đã thử đạt: tin nhắn kèm ảnh tới 10 MB, tab "Hoạt động", cho phép và từ chối trên trang (cho phiên điều phối, subagent, việc sửa file trong worktree,
và worker), và một yêu cầu được giữ đủ 25 phút. Trang mới được thử trên Chrome. Chưa được chạy thử: plugin trong app Claude trên máy tính, macOS, Linux,
Firefox, Safari, và gửi video trong tin nhắn cho phiên thật. Chi tiết: [thiết kế, mục 19](docs/design.md).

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
  bạn trả lời trên trang nếu đã bật duyệt quyền, hoặc bằng `claude attach <mã phiên>` trong terminal. Lệnh hay dùng thì thêm vào `workers.allow`.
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
- `issue.verify`: các loại issue sửa xong phải được kiểm tra lại, ví dụ `"issue": { "verify": ["bug"] }`. Mặc định không có loại nào. Xem "Kiểm tra lại bug
  đã sửa".
- Quy tắc review riêng của dự án: `.github/review-rules.md`. Chỉ quy tắc mức `blocker` mới chặn commit.

**Nhiều account GitHub:** mỗi repo ghi nhớ một account, plugin tự dùng đúng account đó và không tự đổi account đang chọn của máy.
Khi tải dự án về một thư mục trống, plugin hỏi dùng account nào nếu máy có nhiều account, rồi ghi nhớ account đó cho repo.
Muốn dùng PAT thì đặt biến môi trường `GH_TOKEN`; nếu token này thuộc account khác với account đã chọn, plugin dừng và báo.

## Quy ước

Nhánh `feature/12-dang-nhap-google`, commit `feat: #12 Đăng nhập Google`. Ở dự án bật `issue.verify`, commit sửa bug viết `fix: issue #20 Sửa nút Lưu`.
Nhánh chính không bao giờ bị force push.

## Phát triển

```
python tests/run.py                # lượt chạy thường, song song
ORC_TEST_DEEP=1 python tests/run.py      # thêm các test nặng, chạy trước khi phát hành
ORC_TEST_JOBS=4 python tests/run.py      # số nhóm chạy cùng lúc; mặc định 8, hoặc số nhân của máy nếu ít hơn
python tests/run.py test_account   # một module
python tests/browser/run.py        # trang câu hỏi trên Chrome hoặc Edge
claude --plugin-dir plugins/github-orchestrator
python tests/sandbox/run.py OWNER/REPO   # thử trên GitHub thật, chỉ dùng repo nháp
python tests/sandbox/run.py OWNER/REPO lite full_from_empty   # chỉ các kịch bản nêu tên; hai kịch bản này thử bản lite và việc tải từ thư mục trống
```

Hợp đồng kỹ thuật: [docs/architecture.md](docs/architecture.md).
