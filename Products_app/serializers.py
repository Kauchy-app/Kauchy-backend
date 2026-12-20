from rest_framework import serializers
from .models import Product, ProductReviews, ProductRequest, ProductRequestResponse


class ProductReviewSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = ProductReviews
        fields = ['id', 'user', 'user_name', 'rating', 'review', 'created_at']
        read_only_fields = ['user', 'created_at']


class ProductSerializer(serializers.ModelSerializer):
    vendor_username = serializers.CharField(source="vendor_id.username", read_only=True)
    vendor_email = serializers.CharField(source="vendor_id.email", read_only=True)
    vendor_rating = serializers.CharField(source="vendor_id.rating", read_only=True)
    institute = serializers.CharField(source="vendor_id.institute", read_only=True)
    pfp = serializers.URLField(source="vendor_id.profile_url", read_only=True)
    has_liked = serializers.SerializerMethodField()
    current_price = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    on_sale = serializers.BooleanField(read_only=True)

    class Meta:
        model = Product
        fields = "__all__"

    def validate_sale_price(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError("Sale price must be more than 0.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        price = attrs.get('price', getattr(self.instance, 'price', None))
        sale_price = attrs.get('sale_price', getattr(self.instance, 'sale_price', None))
        if sale_price is not None and price is not None and sale_price >= price:
            raise serializers.ValidationError({"sale_price": "Sale price must be lower than the normal price."})
        return attrs

    def get_has_liked(self, obj):
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            return obj.product_likes.filter(user=request.user).exists()
        return False


class ProductRequestResponseSerializer(serializers.ModelSerializer):
    vendor_username = serializers.CharField(source='vendor.username', read_only=True)
    vendor_avatar = serializers.URLField(source='vendor.profile_url', read_only=True)
    product_details = ProductSerializer(source='product', read_only=True)

    class Meta:
        model = ProductRequestResponse
        fields = '__all__'
        read_only_fields = ['vendor', 'request', 'created_at']


class ProductRequestSerializer(serializers.ModelSerializer):
    customer_username = serializers.CharField(source='customer.username', read_only=True)
    customer_avatar = serializers.URLField(source='customer.profile_url', read_only=True)
    responses = ProductRequestResponseSerializer(many=True, read_only=True)
    responses_count = serializers.IntegerField(source='responses.count', read_only=True)

    class Meta:
        model = ProductRequest
        fields = '__all__'
        read_only_fields = ['customer', 'created_at', 'is_active']