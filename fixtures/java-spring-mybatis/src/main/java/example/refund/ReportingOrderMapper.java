package example.refund;

import org.apache.ibatis.annotations.Select;

public interface ReportingOrderMapper {
    @Select("SELECT source_system FROM reporting.orders WHERE id = #{orderId}")
    String sourceSystem(long orderId);
}
