import os
from PIL import Image

def resize_images_in_folder(input_folder, output_folder, target_width):
    # 출력 폴더가 없으면 생성
    if not os.path.exists(output_folder):
        os.makedirs(output_folder)
        
    # 지원하는 이미지 확장자
    valid_extensions = ('.jpg', '.jpeg', '.png', '.bmp', '.webp')
    
    # 폴더 내 모든 파일 탐색
    for filename in os.listdir(input_folder):
        if filename.lower().endswith(valid_extensions):
            img_path = os.path.join(input_folder, filename)
            
            try:
                with Image.open(img_path) as img:
                    # 원본 비율 유지하며 세로 크기 계산
                    width_percent = (target_width / float(img.size[0]))
                    target_height = int((float(img.size[1]) * float(width_percent)))
                    
                    # 이미지 리사이즈 (LANCZOS는 고품질 다운샘플링 필터)
                    resized_img = img.resize((target_width, target_height), Image.Resampling.LANCZOS)
                    
                    # 변환된 이미지 저장
                    output_path = os.path.join(output_folder, filename)
                    resized_img.save(output_path, quality=90) # quality로 용량 조절 가능
                    print(f"변환 완료: {filename} -> ({target_width}x{target_height})")
            except Exception as e:
                print(f"실패: {filename} - 이유: {e}")

# 사용 예시
source_dir = r"C:\Users\home\Pictures\test_size"   # 원본 이미지 폴더 경로
target_dir = r"C:\Users\home\Pictures\test_size\3_400"  # 저장할 폴더 경로
width_size = 400                      # 바꾸고 싶은 가로 해상도 (픽셀 단위)

resize_images_in_folder(source_dir, target_dir, width_size)