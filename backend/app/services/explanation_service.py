import uuid
from typing import Any, Dict, List

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.meal_recommendation import MealRecommendation
from app.models.recommendation_explanation import (
    RecommendationCitation,
    RecommendationExplanation,
)
from app.schemas.nutrition import MealRecommendationResponse
from app.services.health_profile_service import get_profile_by_user_id

MEAL_TYPE_LABELS: Dict[str, str] = {
    "breakfast": "Bữa sáng",
    "lunch": "Bữa trưa",
    "dinner": "Bữa tối",
    "snack": "Bữa phụ",
}

VERIFIED_CITATIONS: List[Dict[str, Any]] = [
    {
        "citation_id": "K001",
        "source_id": "M001",
        "title": "ADA Standards of Care in Diabetes — Section 5: Facilitating Positive Health Behaviors",
        "publisher": "American Diabetes Association (ADA)",
        "published_year": 2024,
        "source_url": "https://diabetesjournals.org/care/issue/49/Supplement_1",
    },
    {
        "citation_id": "K003",
        "source_id": "M001",
        "title": "ADA Standards of Care in Diabetes — Dietary Fiber & Whole Foods",
        "publisher": "American Diabetes Association (ADA)",
        "published_year": 2024,
        "source_url": "https://diabetesjournals.org/care/issue/49/Supplement_1",
    },
    {
        "citation_id": "K014",
        "source_id": "M004",
        "title": "Hướng dẫn chẩn đoán và điều trị đái tháo đường típ 2 (QĐ 5481/QĐ-BYT)",
        "publisher": "Bộ Y tế Việt Nam",
        "published_year": 2020,
        "source_url": "https://bvcdn.org.vn/wp-content/uploads/2024/12/5481-qd-byt-huong-dan-chan-doan-va-dieu-tri-dai-thao-duong-tip-2_11120219.pdf",
    },
    {
        "citation_id": "K025",
        "source_id": "M001",
        "title": "ADA Standards of Care in Diabetes — Sodium & Hypertension Management",
        "publisher": "American Diabetes Association (ADA)",
        "published_year": 2024,
        "source_url": "https://diabetesjournals.org/care/issue/49/Supplement_1",
    },
]


class ExplanationService:
    """Generates, caches, and serves structured clinical explanations for meal recommendations."""

    @staticmethod
    def get_or_create_explanation(
        db: Session,
        recommendation_id: uuid.UUID,
        current_user_id: uuid.UUID,
    ) -> RecommendationExplanation:
        rec = db.get(MealRecommendation, recommendation_id)
        if not rec:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Meal recommendation '{recommendation_id}' not found.",
            )

        if rec.user_id != current_user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to view this explanation.",
            )

        # Return cached historical snapshot if already generated
        existing = db.scalars(
            select(RecommendationExplanation).where(
                RecommendationExplanation.recommendation_id == recommendation_id
            )
        ).first()
        if existing is not None:
            return existing

        rec_data = MealRecommendationResponse.model_validate(rec.recommendation_result)
        profile = get_profile_by_user_id(db, current_user_id)
        input_snap = rec.input_snapshot or {}

        meal_label = MEAL_TYPE_LABELS.get(rec.meal_type, rec.meal_type)
        food_names = [item.food_name for item in rec_data.items]
        foods_text = ", ".join(food_names) if food_names else "chưa có món được chọn"

        # 1. Cá thể hóa năng lượng
        target_daily_kcal = (
            round(profile.target_energy_kcal, 1)
            if profile and profile.target_energy_kcal is not None
            else None
        )
        goal_label = (
            "giảm cân an toàn"
            if profile and profile.nutrition_goal == "weight_loss"
            else "duy trì cân nặng và ổn định đường huyết"
        )
        if target_daily_kcal is not None:
            energy_content = (
                f"{meal_label} cung cấp {rec_data.total_energy_kcal:.0f} kcal "
                f"(Đạm {rec_data.total_protein_g:.1f}g, Béo {rec_data.total_fat_g:.1f}g) "
                f"nằm trong kế hoạch mục tiêu {target_daily_kcal:.0f} kcal/ngày ({goal_label})."
            )
        else:
            energy_content = (
                f"{meal_label} cung cấp {rec_data.total_energy_kcal:.0f} kcal "
                f"(Đạm {rec_data.total_protein_g:.1f}g, Béo {rec_data.total_fat_g:.1f}g), "
                f"cấu trúc theo nguyên tắc Đĩa ăn Đái tháo đường ({len(rec_data.items)} món: {foods_text})."
            )

        # 2. Kiểm soát đường huyết (GI/GL & Carb)
        gi_items = [
            f"{it.food_name} (GI={it.glycemic_index:.0f})"
            for it in rec_data.items
            if it.glycemic_index is not None
        ]
        gi_detail = f" Chỉ số GI ghi nhận: {', '.join(gi_items)}." if gi_items else ""
        glycemic_content = (
            f"Tổng Carbohydrate là {rec_data.total_carbohydrate_g:.1f}g kết hợp {rec_data.total_fiber_g:.1f}g chất xơ "
            f"giúp làm chậm hấp thu glucose sau ăn.{gi_detail}"
        )

        # 3. An toàn bệnh nền & Dị ứng
        active_pref = input_snap.get("dietary_preference") or (
            profile.dietary_preference if profile else None
        )
        pref_text = active_pref if active_pref else "cân bằng ĐTĐ Type 2"

        merged_allergies: List[str] = []
        seen = set()
        for val in (
            list(profile.allergies or [] if profile else [])
            + list(input_snap.get("excluded_allergens") or [])
            + list(input_snap.get("excluded_keywords") or [])
        ):
            if isinstance(val, str) and val.strip() and val.strip().lower() not in seen:
                seen.add(val.strip().lower())
                merged_allergies.append(val.strip())

        allergy_text = (
            f"Đã loại bỏ tuyệt đối các món liên quan tới: {', '.join(merged_allergies)}."
            if merged_allergies
            else "Chưa ghi nhận dị ứng thực phẩm nào trong hồ sơ."
        )

        comorbidities = list(profile.comorbidities or []) if profile else []
        has_hypertension = any(
            isinstance(c, str)
            and ("hypertension" in c.lower() or "tăng huyết áp" in c.lower())
            for c in comorbidities
        )
        sodium_total = (
            rec_data.total_sodium_mg
            if rec_data.total_sodium_mg is not None
            else round(
                sum(i.sodium_mg for i in rec_data.items if i.sodium_mg is not None), 2
            )
        )
        sodium_note = (
            f" Kiểm soát natri ở mức {sodium_total:.0f}mg (ưu tiên ngưỡng an toàn cho bệnh nhân tăng huyết áp)."
            if has_hypertension or (active_pref == "low_sodium")
            else f" Tổng natri ước tính trong bữa: {sodium_total:.0f}mg."
        )
        safety_content = f"Áp dụng chế độ {pref_text}. {allergy_text}{sodium_note}"

        reasoning = [
            {
                "title": "1. Cá thể hóa năng lượng",
                "content": energy_content,
                "source_type": "nutrition_engine",
            },
            {
                "title": "2. Kiểm soát đường huyết (GI/GL & Carb)",
                "content": glycemic_content,
                "source_type": "nutrition_engine",
            },
            {
                "title": "3. An toàn bệnh nền & Dị ứng",
                "content": safety_content,
                "source_type": "nutrition_engine",
            },
        ]

        summary = (
            f"{meal_label} ({foods_text}) đạt {rec_data.total_energy_kcal:.0f} kcal, "
            f"{rec_data.total_carbohydrate_g:.1f}g Carb và {rec_data.total_fiber_g:.1f}g chất xơ, "
            f"được cấu trúc theo chuẩn Plate Method và kiểm tra an toàn dị ứng, bệnh đồng mắc."
        )

        citations = [
            RecommendationCitation(
                citation_id=c["citation_id"],
                source_id=c["source_id"],
                title=c["title"],
                publisher=c["publisher"],
                published_year=c["published_year"],
                source_url=c["source_url"],
            )
            for c in VERIFIED_CITATIONS
        ]

        explanation = RecommendationExplanation(
            recommendation_id=rec.id,
            summary=summary,
            reasoning=reasoning,
            generated_by="nutrition_engine",
            model_name=None,
            citations=citations,
        )
        db.add(explanation)
        db.commit()
        db.refresh(explanation)
        return explanation
