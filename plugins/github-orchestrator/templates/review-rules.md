---
version: 1
# extends: unity-csharp      # thêm bộ quy tắc có sẵn (python, unity-csharp, web) khi plugin không tự nhận ra
# ignore: **/ThirdParty/**, docs/**   # file không cần review code, cách nhau bằng dấu phẩy
---

# Quy tắc review code của dự án

Người phụ trách dự án viết file này và đưa lên như mọi thay đổi khác. Plugin luôn đọc bản trên nhánh gốc ở GitHub (ví
dụ `main`), nên sửa file chỉ có hiệu lực sau khi thay đổi đã vào nhánh gốc.

Mỗi quy tắc là một tiêu đề cấp 2 dạng `## MA-QUY-TAC [mức] Tiêu đề`:
- Mã quy tắc: chữ IN HOA không dấu, số và dấu `-`, bắt đầu bằng chữ, ví dụ `APP-NO-SYNC-IO`. Đặt trùng mã của một quy
  tắc có sẵn thì quy tắc của dự án thay thế quy tắc đó.
- Mức:
  - `blocker`: CHẶN commit cho tới khi code được sửa.
  - `major`: không chặn commit của người dùng, nhưng không cho tự merge kết quả của worker.
  - `minor`: chỉ ghi vào báo cáo review.
- Dòng đầu tiên sau tiêu đề có thể là `paths: **/src/**/*.ts, tools/*.py` (mặc định: mọi file). Đường dẫn trong `paths:`
  và `ignore:` LUÔN tính từ gốc repo. Dự án nằm trong thư mục con (ví dụ `client/game/`) thì viết `**/src/**` hoặc
  `client/game/src/**`, KHÔNG viết `src/**`. Quy tắc không khớp file nào sẽ bị cảnh báo.
- File mà bộ quy tắc có sẵn bỏ qua (ví dụ `*.prefab`, `package-lock.json`) chỉ được review khi một quy tắc của dự án ghi
  rõ chúng trong `paths:`.
- Phần còn lại giải thích quy tắc, nên có ví dụ Sai / Đúng.
- Văn bản trước quy tắc đầu tiên (như đoạn này) không có tác dụng gì.

File sai định dạng thì CẢ file bị bỏ qua (chỉ còn quy tắc có sẵn) và báo cáo review ghi rõ điều đó.

Ví dụ (đang nằm trong khối code nên CHƯA có hiệu lực; chép ra ngoài khối, bỏ hai dòng ```` bao quanh để dùng):

````text
## APP-NO-SYNC-IO [blocker] Không đọc / ghi file đồng bộ trong code xử lý request
paths: **/src/server/**/*.ts

Đọc file đồng bộ làm mọi request khác phải chờ. Dùng API bất đồng bộ hoặc đọc sẵn lúc khởi động.

Sai:

```typescript
const template = fs.readFileSync(path, "utf8");
```

Đúng:

```typescript
const template = await fs.promises.readFile(path, "utf8");
```
````
