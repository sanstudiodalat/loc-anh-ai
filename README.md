# RAW Photo Picker (macOS & Windows)

Tool chạy local tự động lọc & gom ảnh RAW (`.CR2`, `.CR3`, `.NEF`, `.ARW`, `.RAF`, `.DNG`, `.ORF`, `.RW2`, `.PEF`, `.SRW`…) khi khách gửi:
- **Ảnh chọn qua Messenger / Zalo (không có tên file gốc)**: tự động nhận diện bằng hình ảnh giống (đọc JPEG preview nhúng trong RAW, tốc độ cao).
- **Danh sách tên file / tin nhắn** (Zalo, Messenger, Excel, CSV, hoặc chỉ cần số đuôi như `1234`, `0045`).
- **Thư mục ảnh chọn** (JPG, PNG, HEIC…) hoặc **kéo thả ảnh** trực tiếp trên trình duyệt.

## Cách chạy nhanh

### Trên macOS
Nháy đúp vào `Mo_App_Loc_RAW.command` (hoặc chạy `python3 server.py` trong Terminal).

### Trên Windows 10/11
1. Cài Python 3.10+ (tích chọn **Add Python to PATH** khi cài).
2. Nháy đúp vào `Mo_App_Loc_RAW.bat` (lần đầu sẽ tự cài `Pillow` và `NumPy`, sau đó tự mở trình duyệt).

## Đóng gói thành file cài đặt độc lập (`.exe` / `.app`)
Nếu muốn gửi cho máy không cài sẵn Python:
```bash
pip install -r requirements.txt pyinstaller
python build_desktop.py
```
File thành phẩm nằm trong thư mục `dist/` (`RawPhotoPicker.exe` trên Windows hoặc `RawPhotoPicker.app` trên macOS).
