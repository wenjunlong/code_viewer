package example.refund;

import org.apache.ibatis.annotations.Select;

public interface AmbiguousOrderMapper {
    @Select("SELECT id FROM orders WHERE id = #{orderId}")
    long unresolvedOrder(long orderId);
}
